"""v1.105.2 – Settings › Field access (company administrators): hide a field, or show it read only, for chosen users or roles.

GET    /zeo-apps/api/field-access/            the rules (with the names of the screen, field, users and roles), the users and roles
GET    /zeo-apps/api/field-access/screens/    every screen of the active apps with its fields
POST   /zeo-apps/api/field-access/            {model, field, mode: hide|read, users: [id], groups: [id], note, active} → the rule
PUT    /zeo-apps/api/field-access/<id>/       the same, changes the rule
DELETE /zeo-apps/api/field-access/<id>/
"""
from rest_framework.response import Response

from AccessControl import fieldaccess as FA
from .views import Base


def _admin(request):
    u = request.user
    if getattr(u, 'is_superuser', False):
        return True
    try:
        from AccessControl.access import ctx
        return bool(ctx(request).admin)
    except Exception:   # noqa: BLE001
        return False


def _refuse(request):
    if not _admin(request):
        return Response({'detail': FA._tr('Only a company administrator can set field access.')}, status=403)
    return None


def _people():
    from django.db import connection
    from UserManagement.models import CustomUser
    users = [{'id': u.pk, 'name': (f'{u.first_name} {u.last_name}'.strip() if hasattr(u, 'first_name') else '') or u.username,
              'username': u.username, 'email': u.email or ''}
             for u in CustomUser.objects.filter(tenants__schema_name=connection.schema_name, is_active=True).distinct().order_by('username')[:2000]]
    groups = []
    try:
        from django.contrib.auth.models import Group
        from ZeoApps import groupscope as GS
        for g in Group.objects.filter(pk__in=GS.visible_ids()).order_by('name'):
            groups.append({'id': g.pk, 'name': GS.label(g) or g.name})
    except Exception:   # noqa: BLE001
        pass
    return users, groups


def _named(rules, users, groups):
    un = {u['id']: u['name'] for u in users}
    gn = {g['id']: g['name'] for g in groups}
    out = []
    for r in rules:
        x = dict(r)
        try:
            m = FA.get_model(r['model'])
            t = str(m._meta.verbose_name_plural)
            x['screen'] = t[:1].upper() + t[1:]
            x['field_label'] = FA._label(m, r['field'])
        except Exception:   # noqa: BLE001
            x['screen'], x['field_label'] = r['model'], r['field']
        x['user_names'] = [un.get(i, f'#{i}') for i in r.get('users') or []]
        x['group_names'] = [gn.get(i, f'#{i}') for i in r.get('groups') or []]
        out.append(x)
    return out


class FieldAccessView(Base):
    def get(self, request):
        r = _refuse(request)
        if r:
            return r
        users, groups = _people()
        return Response({'rules': _named(FA.load(), users, groups), 'users': users, 'groups': groups, 'history': history()})

    def post(self, request):
        r = _refuse(request)
        if r:
            return r
        try:
            rule = FA.new_rule(dict(request.data), request.user)
        except ValueError as e:
            return Response({'detail': str(e)}, status=400)
        rules = list(FA.load())
        if any(x['model'] == rule['model'] and x['field'] == rule['field'] and x['mode'] == rule['mode']
               and set(x.get('users') or []) == set(rule['users']) and set(x.get('groups') or []) == set(rule['groups']) for x in rules):
            return Response({'detail': FA._tr('The same rule is already there.')}, status=400)
        rules.append(rule)
        FA.save(rules, request.user)
        _log(request, 'added', rule)
        users, groups = _people()
        return Response(_named([rule], users, groups)[0], status=201)


class FieldAccessOneView(Base):
    def put(self, request, rid):
        r = _refuse(request)
        if r:
            return r
        rules = list(FA.load())
        i = next((k for k, x in enumerate(rules) if x.get('id') == rid), None)
        if i is None:
            return Response({'detail': FA._tr('The rule is not there any more.')}, status=404)
        try:
            rule = FA.new_rule(dict(request.data, id=rid), request.user)
        except ValueError as e:
            return Response({'detail': str(e)}, status=400)
        rules[i] = rule
        FA.save(rules, request.user)
        _log(request, 'changed', rule)
        users, groups = _people()
        return Response(_named([rule], users, groups)[0])

    def delete(self, request, rid):
        r = _refuse(request)
        if r:
            return r
        rules = list(FA.load())
        keep = [x for x in rules if x.get('id') != rid]
        if len(keep) == len(rules):
            return Response({'detail': FA._tr('The rule is not there any more.')}, status=404)
        FA.save(keep, request.user)
        _log(request, 'removed', next(x for x in rules if x.get('id') == rid))
        return Response(status=204)


class FieldAccessScreensView(Base):
    def get(self, request):
        r = _refuse(request)
        if r:
            return r
        return Response({'screens': FA.catalogue()})


def _log(request, what, rule):
    """Who changed which field's access, when: kept with the rules (the last 500 changes, shown under the rules)."""
    try:
        from django.utils import timezone
        from .models import CompanyOption
        o = CompanyOption.objects.filter(key=FA.KEY + ':log').first()
        rows = list((o.value or {}).get('rows', [])) if o else []
        rows.append({'at': timezone.now().isoformat(timespec='seconds'), 'by': request.user.email or request.user.username, 'what': what,
                     'model': rule['model'], 'field': rule['field'], 'mode': rule['mode'], 'users': rule.get('users'), 'groups': rule.get('groups')})
        CompanyOption.objects.update_or_create(key=FA.KEY + ':log', defaults={'value': {'rows': rows[-500:]}})
    except Exception:   # noqa: BLE001
        import logging
        logging.getLogger(__name__).exception('field access log')


def history():
    from .models import CompanyOption
    o = CompanyOption.objects.filter(key=FA.KEY + ':log').first()
    return list(reversed((o.value or {}).get('rows', [])))[:100] if o else []
