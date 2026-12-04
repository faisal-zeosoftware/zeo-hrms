"""v1.106.13 (security test) – e-mail templates (Settings › E-mail templates) rendered safely.

They were rendered with Django's full template engine and the database objects of the notice: a template could print
{{ employee.users.password }} (the password hash), session or code fields, or use {% debug %} / {% load %}. Now the same
restricted engine as the print templates (PrintTemplates.engine: no load / include / debug …) and every database object
behind a guard that hides passwords, codes, tokens, keys and bank account numbers. The placeholders of the template screens
({{ emp_first_name }}, {{ doc_number }} …) and fields such as {{ leave_type.name }} work as before."""
import re

from django.db.models import Manager, Model, QuerySet

HIDDEN = re.compile(r'pass|otp|token|secret|hash|session|key|iban|account_n|acc_no|card|cvv|pin_?code', re.I)


class Guard:
    __slots__ = ('_o', '_d')

    def __init__(self, obj, depth=0):
        object.__setattr__(self, '_o', obj)
        object.__setattr__(self, '_d', depth)

    def __getattr__(self, name):
        if name.startswith('_') or HIDDEN.search(name):
            return ''
        v = getattr(self._o, name)
        return guard(v, self._d + 1)

    def __str__(self):
        return str(self._o)

    def __bool__(self):
        return bool(self._o)


def guard(v, depth=0):
    if depth > 6:
        return str(v) if isinstance(v, Model) else v
    if isinstance(v, Model):
        return Guard(v, depth)
    if isinstance(v, (Manager, QuerySet)):
        try:
            return [Guard(x, depth) for x in v.all()[:200]]
        except Exception:   # noqa: BLE001
            return []
    if callable(v) and not isinstance(v, type):
        if getattr(v, 'alters_data', False):
            return ''
        return lambda: guard(v(), depth + 1)
    if isinstance(v, dict):
        return {k: ('' if isinstance(k, str) and HIDDEN.search(k) and k not in SAFE_KEYS else guard(x, depth + 1)) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [guard(x, depth + 1) for x in v]
    return v


SAFE_KEYS = {'doc_number', 'document_number'}


def render(source, context):
    """the template text with the notice's values; a forbidden tag is left out"""
    from django.template import Context
    from PrintTemplates.engine import FORBIDDEN, engine
    src = re.sub(r'{%-?\s*(load|include|extends|block|endblock|url|debug|ssi|csrf_token|autoescape|endautoescape|static|get_static_prefix|get_media_prefix|lorem)\b[^%]*%}', '', str(source or ''))
    if FORBIDDEN.search(src):
        src = FORBIDDEN.sub('', src)
    # filters the restricted engine does not have (|safe would print a value's HTML unescaped) are dropped, not an error
    src = re.sub(r"""\|\s*(safe|safeseq|pprint|ljust|rjust|center|unordered_list)\b(:("[^"]*"|'[^']*'|[^\s}|]+))?""", '', src)
    tpl = engine().from_string(src)
    return tpl.render(Context({k: guard(v) for k, v in dict(context or {}).items()}, autoescape=True))
