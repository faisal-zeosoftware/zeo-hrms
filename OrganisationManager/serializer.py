from zeo.workflow_utils import replace_existing_workflows
from EmpManagement.email_utils import warn_if_email_not_configured
from .models import (brnch_mstr,dept_master,desgntn_master,DocumentNumbering,
                     ctgry_master,FiscalPeriod,FiscalYear,CompanyPolicy,
                     Announcement,AnnouncementView,AnnouncementComment,Asset,AssetAllocation,AssetType, AssetRequest,AssetCustomField,AssetReport,
                     AssetCustomFieldValue,AssetTransactionReport,GratuityTable,Folder, Document,AssetEmailTemplate,AssetApprovalLevel,AssetApproval,UserBranchAccess,BranchGeoFence, AssetApprovalWorkflow,AssetNotification)
from rest_framework import serializers
from tenant_users.tenants.models import UserTenantPermissions
from django.contrib.auth.models import Permission,Group
from calendars .models import assign_holiday,holiday,holiday_calendar
from django.utils import timezone
from ProjectManagement .serializer import ProjectSerializer
from EmpManagement .models import EmailConfiguration
from django.db import models


def _data_uri_files(data, *keys):
    """v1.62.0 people: a file may come as a data URI (JSON clients, the data workbook – company policies, document
    library) – it becomes an uploaded file; everything else is left as it was."""
    if not hasattr(data, 'get') or not any(isinstance(data.get(k), str) and str(data.get(k)).startswith('data:') for k in keys):
        return data
    import base64
    from django.core.files.base import ContentFile
    data = data.copy() if hasattr(data, 'copy') else dict(data)
    for k in keys:
        v = data.get(k)
        if isinstance(v, str) and v.startswith('data:') and ';base64,' in v:
            head, raw = v.split(';base64,', 1)
            ext = {'application/pdf': 'pdf', 'image/png': 'png', 'image/jpeg': 'jpg'}.get(head[5:], 'bin')
            base = str(data.get('name') or data.get('title') or 'document').strip().replace(' ', '-').replace('/', '-')[:60]
            try:
                data[k] = ContentFile(base64.b64decode(raw), name=f'{base}.{ext}')
            except (ValueError, TypeError):
                raise serializers.ValidationError({k: ['The file could not be read.']})
    return data

class CompanyPolicySerializer(serializers.ModelSerializer):
    class Meta:
        model = CompanyPolicy
        fields = '__all__'
        read_only_fields = ['created_by']

    def to_internal_value(self, data):   # v1.62.0 people
        return super().to_internal_value(_data_uri_files(data, 'policy_file'))

    def validate_title(self, value):
        title = value.strip()

        qs = CompanyPolicy.objects.filter(title__iexact=title)

        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)

        if qs.exists():
            raise serializers.ValidationError(
                "A company policy with this title already exists."
            )

        return title

    def create(self, validated_data):
        request = self.context.get("request")
        if request and request.user.is_authenticated:
            validated_data["created_by"] = request.user
        return super().create(validated_data)
    
    def to_representation(self, instance):
        rep = super(CompanyPolicySerializer, self).to_representation(instance)
        if instance.branch.exists():
            rep['branch'] = [branch.branch_name for branch in instance.branch.all()]
        if instance.department:
            rep['department'] =instance.department.dept_name
        if instance.category:
            rep['category'] =instance.category.ctgry_title
        if instance.designation:
            rep['designation'] =instance.designation.desgntn_job_title
        if instance.specific_users.exists():
            rep['specific_users'] = [user.username for user in instance.specific_users.all()]
        return rep


    
#DEPARTMENT SERIALIZER
class DeptSerializer(serializers.ModelSerializer):
    # dept_created_by = serializers.HiddenField(default=serializers.CurrentUserDefault())
    # dept_updated_by = serializers.HiddenField(default=serializers.CurrentUserDefault())
    class Meta:
        model = dept_master
        fields= '__all__'
    def to_representation(self, instance):
        rep = super(DeptSerializer, self).to_representation(instance)
        if instance.branch.exists():
            rep['branch'] = [branch.branch_name for branch in instance.branch.all()]
        return rep
    
class DeptUploadSerializer(serializers.ModelSerializer):
    file = serializers.FileField(write_only=True)
    class Meta:
        model = dept_master
        fields= '__all__'

#DESIGNATION SERIALIZER
class DesgSerializer(serializers.ModelSerializer):
    desgntn_created_by = serializers.HiddenField(default=serializers.CurrentUserDefault())
    desgntn_updated_by = serializers.HiddenField(default=serializers.CurrentUserDefault())
    class Meta:
        model = desgntn_master
        fields= '__all__'
    def to_representation(self, instance):
        rep = super(DesgSerializer, self).to_representation(instance)
        if instance.branch.exists():
            rep['branch'] = [branch.branch_name for branch in instance.branch.all()]
        return rep
class DesgUploadSerializer(serializers.ModelSerializer):
    file = serializers.FileField(write_only=True)
    class Meta:
        model = desgntn_master
        fields= '__all__'




#CATOGARY SERIALIZER
class CtgrySerializer(serializers.ModelSerializer):
    ctgry_created_by = serializers.HiddenField(default=serializers.CurrentUserDefault())
    ctgry_updated_by = serializers.HiddenField(default=serializers.CurrentUserDefault())
    class Meta:
        model = ctgry_master
        fields= '__all__'
    def to_representation(self, instance):
        rep = super(CtgrySerializer, self).to_representation(instance)
        if instance.branch.exists():
            rep['branch'] = [branch.branch_name for branch in instance.branch.all()]
        try:   # v1.67.0 (item 23): the category's rest days from the weekend records (calendars/workdays.py reads the same)
            from AttendancePlus import v167
            wr = self.context.get('_weekend_rules') if isinstance(self.context, dict) else None
            if wr is None:
                from calendars.workdays import WeekendRules
                wr = WeekendRules()
                if isinstance(self.context, dict):
                    self.context['_weekend_rules'] = wr
            rd = v167.rest_days_of('category', instance.pk, wr)
            rep['rest_days'] = rd['days']
            rep['rest_days_info'] = rd
        except Exception:
            pass
        return rep

    # v1.67.0 (item 23): rest-day chips on the category form – written as the category's weekend (assign_weekend related_to
    # 'category'); half days, alternate weeks and a change from a date stay on the Weekend calendar screens
    def to_internal_value(self, data):
        out = super().to_internal_value(data)
        self._rest_days = None
        if hasattr(data, 'get') and 'rest_days' in data:
            from AttendancePlus import v167
            raw = data.getlist('rest_days') if hasattr(data, 'getlist') and len(data.getlist('rest_days')) > 1 else data.get('rest_days')
            try:
                self._rest_days = v167.norm_days(raw)
            except ValueError:
                from Translations.i18n import tr
                raise serializers.ValidationError({'rest_days': tr('Choose the rest days from Mon … Sun.')})
        return out

    def _save_rest_days(self, obj):
        days = getattr(self, '_rest_days', None)
        if days is None:
            return
        from AttendancePlus import v167
        cur = v167.rest_days_of('category', obj.pk)
        if days == cur['days']:
            return
        req = self.context.get('request')
        if req is not None and not v167.can_set_weekends(req):
            from Translations.i18n import tr
            raise serializers.ValidationError({'rest_days': tr('You may not change weekends (Assign weekend rights).')})
        try:
            v167.set_rest_days('category', [obj.pk], days, getattr(req, 'user', None))
        except ValueError as e:
            raise serializers.ValidationError({'rest_days': str(e)})

    def create(self, validated_data):
        from django.db import transaction
        with transaction.atomic():
            obj = super().create(validated_data)
            self._save_rest_days(obj)
        return obj

    def update(self, instance, validated_data):
        from django.db import transaction
        with transaction.atomic():
            obj = super().update(instance, validated_data)
            self._save_rest_days(obj)
        return obj
#CATEGARY Bulupload SERIALIZER
class CtgryUploadSerializer(serializers.ModelSerializer):
    file = serializers.FileField(write_only=True)
    class Meta:
        model = ctgry_master
        fields= '__all__'

class FiscalYearSerializer(serializers.ModelSerializer):
    class Meta:
        model = FiscalYear
        fields = '__all__'

class PeriodSerializer(serializers.ModelSerializer):
    class Meta:
        model = FiscalPeriod
        fields = '__all__'

class permserializer(serializers.ModelSerializer):
    # v1.28.1: name, app and model too, so the permission grouping screen can list every permission (new modules
    # included) under a readable heading instead of only the hand-picked ones
    name = serializers.CharField(read_only=True)
    app = serializers.CharField(source='content_type.app_label', read_only=True)
    model = serializers.CharField(source='content_type.model', read_only=True)

    class Meta:
        model=Permission
        fields=['id','codename','name','app','model']

class GroupSerializer(serializers.ModelSerializer):
    permissions = serializers.PrimaryKeyRelatedField(
        many=True, queryset=Permission.objects.all()
    )
    # v1.62.0 isolation: a group name only has to be unique in the company (the view stores a server-wide free name)
    name = serializers.CharField(max_length=120)
    class Meta:
        model = Group
        fields='__all__'
    
    def validate_name(self, v):
        # v1.62.0 isolation: stored names stay unique on the server – checked here where the name is saved as given
        # (public schema / platform maintenance of the templates); in a company the view checks the company's names
        from ZeoApps import groupscope
        req = self.context.get('request')
        if not groupscope.schema() or (req is not None and req.query_params.get('scope') == 'template'):
            qs = Group.objects.filter(name=v.strip())
            if self.instance is not None:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise serializers.ValidationError('group with this name already exists.')
        return v.strip()

    def to_representation(self, instance):
        representation = super().to_representation(instance)
        representation['permissions'] = permserializer(instance.permissions.all(), many=True).data
        try:   # v1.62.0 isolation: the name the open company gave it ("HR Manager" for its own copy of the standard group)
            from ZeoApps import groupscope
            if groupscope.schema():
                representation['name'] = groupscope.label(instance)
                tid = (groupscope.rows().get(instance.pk) or (None, ''))[0]
                representation['company_copy'] = bool(tid)
                representation['standard'] = groupscope.is_standard_name(instance.name)
        except Exception:
            pass
        return representation

class PermissionSerializer(serializers.ModelSerializer):
    user = serializers.CharField(source="profile.username", read_only=True)

    def validate_profile(self, value):
        # v1.67.17 (checklist 10.2): "user tenant permissions with this profile already exists." – said in words
        from Translations.i18n import tr as _tr
        qs = UserTenantPermissions.objects.filter(profile=value)
        if self.instance is not None:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError(_tr('This user already has permission groups – change that row instead.'))
        return value
    def to_representation(self, instance):
        representation = super().to_representation(instance)
        # v1.62.0 speed: a group is turned into JSON once per list (every user of a group repeated its ~1,600 permissions)
        memo = self.__dict__.setdefault('_zgroup_memo', {})
        groups = []
        try:   # v1.106.13 another company's groups of a login (a system administrator is in every company's "Company administrators")
            from ZeoApps import groupscope as _gs   # are not this company's – each one with its ~5,600 rights made the Users list run out of memory
            _foreign = _gs.foreign_ids()
        except Exception:   # noqa: BLE001
            _foreign = set()
        for g in instance.groups.all():
            if g.pk in _foreign:
                continue
            if g.pk not in memo:
                # v1.67.8 (fixes): the group with its permissions and their content types in 3 queries – the 1.67.6 "Company
                # administrators" group holds every right, and one query per right made this list take 25 s per company
                from django.contrib.auth.models import Group as _G
                g2 = _G.objects.prefetch_related('permissions__content_type').filter(pk=g.pk).first() or g
                memo[g.pk] = GroupSerializer(g2).data
            groups.append(memo[g.pk])
        representation['groups'] = groups
        # v1.106.13 a system administrator has every right: their ~5,600 direct rights are not listed (the Users list of a company whose
        # 126 logins were system administrators read 660,000 rights and the server ran out of memory)
        representation['user_permissions'] = [] if instance.is_superuser else permserializer(instance.user_permissions.select_related('content_type'), many=True).data   # v1.67.8 (fixes)
        return representation

    class Meta:
        model = UserTenantPermissions
        fields = '__all__'
        extra_kwargs = {'profile': {'validators': []}}   # v1.67.17: checked in validate_profile with a message in words


class DocumentNumberingSerializer(serializers.ModelSerializer):

    class Meta:
        model = DocumentNumbering
        fields = '__all__'
        validators = []   # v1.67.17 (checklist 10.2): the framework's "The fields branch_id, type must make a unique set." – own message below

    def validate(self, data):
        from Translations.i18n import tr as _tr
        br = data.get('branch_id', getattr(self.instance, 'branch_id', None))
        tp = data.get('type', getattr(self.instance, 'type', None))
        qs = DocumentNumbering.objects.filter(branch_id=br, type=tp)
        if self.instance is not None:
            qs = qs.exclude(pk=self.instance.pk)
        if br is not None and tp and qs.exists():
            raise serializers.ValidationError(_tr('This branch already has a numbering row for this document type – change that row instead.'))
        return data
    def to_representation(self, instance):
        rep = super(DocumentNumberingSerializer, self).to_representation(instance)
        if instance.branch_id:  # Check if emp_state_id is not None
            rep['branch_id'] = instance.branch_id.branch_name
        # if instance.category:  # Check if emp_state_id is not None
        #     rep['category'] = instance.category.ctgry_title
        return rep
    
class AnnouncementSerializer(serializers.ModelSerializer):
    class Meta:
        model = Announcement
        fields = '__all__'

    def validate(self, attrs):
        # v1.67.19 (field check): "Show until" before "Show from" was saved from the Announcements register (the pop-up form
        # checked it, the register's own form did not) – the announcement then never showed
        a = super().validate(attrs)
        start = a.get('schedule_at', getattr(self.instance, 'schedule_at', None))
        end = a.get('expires_at', getattr(self.instance, 'expires_at', None))
        if start and end and end <= start:
            from Translations.i18n import tr
            raise serializers.ValidationError({'expires_at': [tr('"Show until" must be after "Show from".')]})
        return a

    def to_representation(self, instance):
        rep = super( AnnouncementSerializer, self).to_representation(instance)
        if instance.branches.exists():
            rep['branches'] = [branches.branch_name for branches in instance.branches.all()]
        if instance.specific_employees.exists():
            rep['specific_employees'] = [emp.emp_code for emp in instance.specific_employees.all()]
        if instance.department.exists():
            rep['department']=[dept.dept_name for dept in instance.department.all()]
        if instance.designation.exists():
            rep['designation']=[designation.desgntn_job_title for designation in instance.designation.all()]
        if instance.category.exists():
            rep['category']=[cate.ctgry_title for cate in instance.category.all()]
        
        return rep
    
class AnnouncementViewSerializer(serializers.ModelSerializer):
    class Meta:
        model = AnnouncementView
        fields = '__all__'
class AnnouncementCommentSerializer(serializers.ModelSerializer):
    employee_name = serializers.CharField(source='employee.first_name', read_only=True)
    class Meta:
        model = AnnouncementComment
        fields = ['id', 'announcement', 'employee', 'comment', 'created_at', 'employee_name']

class AssetCustomFieldValueSerializer(serializers.ModelSerializer):
    def validate(self, attrs):
        # v1.12.0: the model check was switched off – the value must belong to the asset's type, match the field
        # type / options, and there is one value per asset and field
        from django.utils.dateparse import parse_date
        asset = attrs.get('asset', getattr(self.instance, 'asset', None))
        field = attrs.get('custom_field', getattr(self.instance, 'custom_field', None))
        value = attrs.get('field_value', getattr(self.instance, 'field_value', None))
        if not asset or not field:
            raise serializers.ValidationError({'custom_field': 'Choose the asset and the custom field.'})
        if field.asset_type_id and field.asset_type_id != asset.asset_type_id:
            raise serializers.ValidationError({'custom_field': f'"{field.custom_field}" is not a field of the asset type {asset.asset_type}.'})
        dup = AssetCustomFieldValue.objects.filter(asset=asset, custom_field=field)
        if self.instance:
            dup = dup.exclude(pk=self.instance.pk)
        if dup.exists():
            raise serializers.ValidationError({'custom_field': f'{asset} already has a value for "{field.custom_field}". Edit that value instead.'})
        if value not in (None, '') and (field.data_type or 'text') not in ('text', 'date', 'dropdown', 'radio', 'checkbox'):
            # v1.16.0: the other field types of the one asset designer (number, e-mail, multi-select …)
            from DataTools.onedesign import asset_typed
            try:
                attrs['field_value'] = asset_typed(field, value, required=False)
            except ValueError as e:
                raise serializers.ValidationError({'field_value': str(e)})
        elif value not in (None, ''):
            t = field.data_type or 'text'
            if t == 'date' and parse_date(str(value)[:10]) is None:
                raise serializers.ValidationError({'field_value': 'Enter a date (YYYY-MM-DD).'})
            if t in ('dropdown', 'radio'):
                opts = [str(o) for o in ((field.dropdown_values if t == 'dropdown' else field.radio_values) or [])]
                hit = {o.lower(): o for o in opts}.get(str(value).strip().lower())   # v1.105.2 "medium" is Medium (as the other designers)
                if hit is None:
                    raise serializers.ValidationError({'field_value': f'Choose one of: {", ".join(opts)}.'})
                attrs['field_value'] = hit
            if t == 'checkbox':
                opts = [str(o) for o in (field.checkbox_values or [])]
                low = {o.lower(): o for o in opts}
                items = [v.strip() for v in str(value).split(',') if v.strip()]
                bad = [v for v in items if v.lower() not in low]
                if bad:
                    raise serializers.ValidationError({'field_value': f'{", ".join(bad)} is not an option ({", ".join(opts)}).'})
                attrs['field_value'] = ','.join(low[v.lower()] for v in items)
        return attrs

    def to_representation(self, instance):
        rep = super(AssetCustomFieldValueSerializer, self).to_representation(instance)
        if instance.asset:  # Check if emp_state_id is not None
            rep['asset'] = instance.asset.name
        if instance.custom_field:  # Check if emp_state_id is not None
            rep['custom_field'] = instance.custom_field.custom_field
        return rep
    class Meta:
        model = AssetCustomFieldValue
        fields = '__all__'   

class AssetCustomFieldSerializer(serializers.ModelSerializer):
    field_values = AssetCustomFieldValueSerializer(many=True, read_only=True)
    # v1.16.0: the asset form's one designer has every field type of the other designers (not only the first five)
    data_type = serializers.CharField(max_length=20, required=False, allow_null=True, allow_blank=True)
    class Meta:
        model = AssetCustomField
        fields = '__all__'

    def to_representation(self, instance):
        rep = super().to_representation(instance)
        try:   # v1.16.0: mandatory, section, order, help text, example, rules (FormSetting 'layout:asset')
            from DataTools.onedesign import asset_field_json, asset_meta
            if getattr(self, '_zmeta', None) is None:
                self._zmeta = asset_meta()
            j = asset_field_json(instance, self._zmeta)
            rep.update({k: j[k] for k in ('required', 'section', 'order', 'help_text', 'placeholder', 'example', 'rules', 'default', 'options', 'alias_of')})
            rep['mandatory'] = j['required']
        except Exception:
            pass
        return rep

    def _layout(self, instance, old_name=None):
        from DataTools.forms import set_layout, set_mandatory, LAYOUT_KEYS
        from DataTools.fieldrules import RULE_KEYS
        raw = self.initial_data if hasattr(self, 'initial_data') and hasattr(self.initial_data, 'get') else {}
        user = getattr(self.context.get('request'), 'user', None) if isinstance(self.context, dict) else None
        if old_name and old_name != instance.custom_field:
            set_layout('asset', instance.custom_field, None, old_name=old_name)
            from DataTools.forms import _mandatory_map
            m = _mandatory_map('asset')
            if old_name in m:
                set_mandatory('asset', instance.custom_field, m[old_name], old_name=old_name)
        if any(k in raw for k in LAYOUT_KEYS + RULE_KEYS + ('rules',)):
            set_layout('asset', instance.custom_field, raw, user, data_type=instance.data_type)
        if 'mandatory' in raw or 'required' in raw:
            flag = str(raw.get('mandatory', raw.get('required'))).lower() in ('true', '1', 'yes')
            set_mandatory('asset', instance.custom_field, flag, user)

    def create(self, validated_data):
        inst = super().create(validated_data)
        self._layout(inst)
        return inst

    def update(self, instance, validated_data):
        old = instance.custom_field
        inst = super().update(instance, validated_data)
        self._layout(inst, old_name=old)
        return inst

    def validate(self, attrs):
        # v1.12.0: clear messages instead of the model's generic errors
        name = (attrs.get('custom_field', getattr(self.instance, 'custom_field', '')) or '').strip()
        if not name:
            raise serializers.ValidationError({'custom_field': 'Enter the field name.'})
        others = AssetCustomField.objects.filter(custom_field__iexact=name)
        if self.instance:
            others = others.exclude(pk=self.instance.pk)
        if others.exists():
            raise serializers.ValidationError({'custom_field': f'A field called "{name}" already exists. Field names are unique across all asset types – use another name.'})
        # v1.16.0: one designer per form – not a copy of a built-in asset field or of a generic extra field
        from DataTools.onedesign import check_new_custom_field, ASSET_TYPES
        msg = check_new_custom_field('asset', name, exclude_name=getattr(self.instance, 'custom_field', None))
        if msg:
            raise serializers.ValidationError({'custom_field': msg})
        t = attrs.get('data_type', getattr(self.instance, 'data_type', None)) or 'text'
        if t not in ASSET_TYPES:
            raise serializers.ValidationError({'data_type': f'Choose a field type ({", ".join(ASSET_TYPES)}).'})
        if t == 'checkbox' and not attrs.get('checkbox_values') and not getattr(self.instance, 'checkbox_values', None):
            attrs['checkbox_values'] = ['Yes', 'No']
        key = {'dropdown': 'dropdown_values', 'radio': 'radio_values', 'checkbox': 'checkbox_values', 'multiselect': 'dropdown_values'}.get(t)
        if key:
            vals = attrs.get(key, getattr(self.instance, key, None))
            if isinstance(vals, str):
                vals = [v.strip() for v in vals.split(',') if v.strip()]
                attrs[key] = vals
            if not vals or not isinstance(vals, list) or not any(str(v).strip() for v in vals):
                raise serializers.ValidationError({key: f'Enter the {t} options, separated by commas.'})
        attrs['custom_field'] = name
        return attrs
class AssetTypeSerializer(serializers.ModelSerializer):
    # v1.12.0: was AssetCustomFieldValueSerializer(source='field_values') – AssetType has no field_values; its fields are custom_fields
    asset_custom_fields = AssetCustomFieldSerializer(many=True, read_only=True, source='custom_fields')
    class Meta:
        model = AssetType
        fields = '__all__'
    def to_representation(self, instance):
        rep = super(AssetTypeSerializer, self).to_representation(instance)
        if instance.branch:
           rep['branch'] = [branch.branch_name for branch in instance.branch.all()]
        return rep
        
class AssetSerializer(serializers.ModelSerializer):
    asset_custom_fields=AssetCustomFieldValueSerializer(many=True, read_only=True, source='custom_field_values')
    class Meta:
        model = Asset
        fields = '__all__'
    def to_representation(self, instance):
        rep = super(AssetSerializer, self).to_representation(instance)
        if instance.asset_type:
            rep['asset_type'] =instance.asset_type.name
        return rep
    

class AssetApprovalLevelSerializer(serializers.ModelSerializer):
    class Meta:
        model = AssetApprovalLevel
        fields = '__all__'
    def validate(self, attrs):
        level = attrs.get('level')   # ✅ FIXED
        asset_type = attrs.get('asset_type')
        branches = attrs.get('branch') or []  # safe fallback

        for branch in branches:
            if AssetApprovalLevel.objects.filter(
                level=level,
                workflow__asset_type=asset_type,
                workflow__branch=branch
            ).exists():
                raise serializers.ValidationError(
                    f"An approval level with level={level} already exists "
                    f"for branch '{branch}' and asset type '{asset_type}'."
                )

        return attrs
    def to_representation(self, instance):
        rep = super(AssetApprovalLevelSerializer, self).to_representation(instance)
        if instance.approver:  
            rep['approver'] = instance.approver.username
        return rep
    
class AssetApprovalWorkflowSerializer(serializers.ModelSerializer):
    levels = AssetApprovalLevelSerializer(many=True,source='asset_levels')
    # created_by = serializers.HiddenField(default=serializers.CurrentUserDefault())

    class Meta:
        model = AssetApprovalWorkflow
        fields = '__all__'
    def to_representation(self, instance):
        rep = super(AssetApprovalWorkflowSerializer, self).to_representation(instance)
        if instance.branch:
           rep['branch'] = [branch.branch_name for branch in instance.branch.all()]
        if instance.asset_type:
            rep['asset_type'] = instance.asset_type.name
        return rep

    def create(self, validated_data):
        levels_data = validated_data.pop('asset_levels', [])  # ✅ FIXED
        branches = validated_data.pop('branch', [])

        replace_existing_workflows(AssetApprovalWorkflow, branches, asset_type=validated_data.get('asset_type'))  # latest configuration wins
        workflow = AssetApprovalWorkflow.objects.create(**validated_data)

        if branches:
            workflow.branch.set(branches)

        # ---------------- MULTI APPROVAL ----------------
        if workflow.approval_type == 'multi_approval':

            AssetApprovalLevel.objects.bulk_create([
                AssetApprovalLevel(workflow=workflow, **level)
                for level in levels_data
            ])

        # ---------------- NO APPROVAL ----------------
        elif workflow.approval_type == 'no_approval':

            AssetApprovalLevel.objects.create(
                workflow=workflow,
                level=1,
                role='Auto Level',
                approver=None
            )

        # ---------------- REPORTING MANAGER ----------------
        elif workflow.approval_type == 'reporting_manager':

            reporting_manager = None

            request = self.context.get('request')

            if request and hasattr(request.user, 'employee'):
                reporting_manager = request.user.employee.reporting_manager

            AssetApprovalLevel.objects.create(
                workflow=workflow,
                level=1,
                role='Reporting Manager',
                approver=reporting_manager
            )

        return workflow


    def update(self, instance, validated_data):
        levels_data = validated_data.pop('asset_levels', None)
        branches = validated_data.pop('branch', None)

        for attr, value in validated_data.items():
            setattr(instance, attr, value)

        instance.save()

        if branches is not None:
            instance.branch.set(branches)

        instance.asset_levels.all().delete()

        # ---------------- MULTI APPROVAL ----------------
        if instance.approval_type == 'multi_approval':

            if levels_data is not None:
                AssetApprovalLevel.objects.bulk_create([
                    AssetApprovalLevel(workflow=instance, **level)
                    for level in levels_data
                ])

        # ---------------- NO APPROVAL ----------------
        elif instance.approval_type == 'no_approval':

            AssetApprovalLevel.objects.create(
                workflow=instance,
                level=1,
                role='Auto Level',
                approver=None
            )

        # ---------------- REPORTING MANAGER ----------------
        elif instance.approval_type == 'reporting_manager':

            reporting_manager = None
            request = self.context.get('request')

            if request and hasattr(request.user, 'employee'):
                reporting_manager = request.user.employee.reporting_manager

            AssetApprovalLevel.objects.create(
                workflow=instance,
                level=1,
                role='Reporting Manager',
                approver=reporting_manager
            )

        return instance
    

class AssetApprovalSerializer(serializers.ModelSerializer):
    delegation_details = serializers.SerializerMethodField()

    class Meta:
        model = AssetApproval
        fields = '__all__'

    def get_delegation_details(self, obj):
        return {
            "delegate_to_id": obj.deligate_to.id if obj.deligate_to else None,
            "delegate_to": obj.deligate_to.username if obj.deligate_to else None,
            "response": obj.deligate_response,
            "is_deligate": obj.is_deligate,
        }

    def to_representation(self, instance):
        rep = super(AssetApprovalSerializer, self).to_representation(instance)
        if instance.asset_request:  
            rep['asset_request'] = str(instance.asset_request.document_number)
        if instance.approver:  
            rep['approver'] = instance.approver.username
        if instance.deligate_to:
            rep['deligate_to'] = instance.deligate_to.id if instance.deligate_to else None       
        return rep    
    
class AssetAllocationSerializer(serializers.ModelSerializer):
    class Meta:
        model = AssetAllocation
        fields = '__all__'
    def to_representation(self, instance):
        rep = super().to_representation(instance)
        if instance.asset:
            rep['asset'] = instance.asset.name  
        if instance.employee:
            rep['employee'] = instance.employee.emp_code

        return rep
    
class AssetEmailTemplateSerializer(serializers.ModelSerializer):
    class Meta:
        model = AssetEmailTemplate
        fields = '__all__'
    def validate(self, attrs):
        template_type=attrs.get("template_type")
        temp=AssetEmailTemplate.objects.filter(template_type=template_type)
        if self.instance:
            temp=temp.exclude(id=self.instance.id)
        if __import__('EmpManagement.utils', fromlist=['x']).template_scope_clash(temp, attrs, self.instance):   # v1.73.19 (item 7): other branches allowed
            raise serializers.ValidationError({"template_name": f"{template_type} template already exists."
        })
        return attrs

class AssetNotifySerializer(serializers.ModelSerializer):
    class Meta:
        model = AssetNotification
        fields = '__all__'




class AssetRequestSerializer(serializers.ModelSerializer):
    approvals = AssetApprovalSerializer(many=True, read_only=True)

    class Meta:
        model = AssetRequest
        fields = '__all__'
    def validate(self, attrs):
        # Email is best-effort: the request is saved and the in-app notification is created even when
        # Settings -> Email Configuration is missing or incomplete (it used to block every request).
        warn_if_email_not_configured()
        asset_type = attrs.get('asset_type')
        requested_asset = attrs.get('requested_asset')
        employee = attrs.get('employee')

        # ---------------- BASIC CHECKS ---------------- #
        if not asset_type:
            raise serializers.ValidationError({
                "asset_type": "Asset Type is required."
            })

        # v1.73.1 (ESS test B2) the self-service form asks for the asset type only – HR picks the asset when it allocates one.
        # The field was required here (the model allows it empty), so every asset request from self-service failed.

        # ---------------- ASSET VALIDATION ---------------- #
        if requested_asset and requested_asset.asset_type.id != asset_type.id:
            raise serializers.ValidationError({
                "requested_asset": "Selected asset does not belong to this asset type."
            })

        if requested_asset and requested_asset.status != 'available':
            raise serializers.ValidationError({
                "requested_asset": f"Asset not available (current status: {requested_asset.status})."
            })

        # ---------------- WORKFLOW VALIDATION ---------------- #
        workflow = None
        first_level = None
        approval_type = None

        if employee and getattr(employee, "emp_branch_id", None):

            # ✅ M2M SAFE QUERY
            workflow = AssetApprovalWorkflow.objects.filter(
                asset_type=asset_type,
                branch__in=[employee.emp_branch_id]
            ).first()

            # ✅ FALLBACK
            if not workflow:
                workflow = AssetApprovalWorkflow.objects.filter(
                    asset_type=asset_type
                ).first()

            # ---------------- COMMON WORKFLOW ---------------- #
            if not workflow:
                workflow = AssetApprovalWorkflow.objects.filter(
                    asset_type__isnull=True,
                    branch__in=[employee.emp_branch_id]
                ).first()

            if not workflow:
                workflow = AssetApprovalWorkflow.objects.filter(
                    asset_type__isnull=True
                ).first()

            # ❌ ONLY THIS SHOULD BLOCK
            if not workflow and __import__('ZeoAdmin.approval_defaults', fromlist=['x']).fill_missing():   # v1.88.0 (#203) no chain: "No approval" is made, never refused
                workflow = AssetApprovalWorkflow.objects.filter(
                    asset_type=asset_type,
                    branch__in=[employee.emp_branch_id]
                ).first()
            if not workflow:
                raise serializers.ValidationError({
                    "approval": "Approval workflow is not configured."
                })

            # ---------------- LEVEL FETCH ---------------- #
            first_level = AssetApprovalLevel.objects.filter(
                workflow=workflow
            ).order_by("level").first()

            # ✅ 🔥 FIX: DO NOT BLOCK FOR NO_APPROVAL / REPORTING_MANAGER
            approval_type = workflow.approval_type

            if not first_level and approval_type == "multi_approval":
                raise serializers.ValidationError({
                    "approval": "Approval levels are not configured."
                })

            # ---------------- REPORTING MANAGER CHECK ---------------- #
            if approval_type == "reporting_manager":
                if __import__('LeavePolicy.approvers', fromlist=['pick']).pick(getattr(employee, 'emp_reporting_manager', None), employee)[0] is None:   # v1.73.19 (item 5): no manager → HR
                    raise serializers.ValidationError({
                        "reporting_manager": "Employee has no reporting manager assigned."
                    })

        return attrs

    def to_representation(self, instance):
        rep = super(AssetRequestSerializer, self).to_representation(instance)

        # Show names in response, but IDs remain for POST
        if instance.asset_type:
            rep['asset_type'] = instance.asset_type.name

        if instance.employee:
            rep['employee'] = instance.employee.emp_code

        if instance.requested_asset:
            rep['requested_asset'] = instance.requested_asset.name

        if instance.branch:
            rep['branch']=instance.branch.branch_name

        return rep
    

class AssetReportSerializer(serializers.ModelSerializer):
    class Meta:
        model = AssetReport
        fields = '__all__'
        extra_kwargs = {'file_name': {'required': True, 'allow_null': False, 'allow_blank': False}}   # v1.107.2 (QA 7/16) an empty body made a nameless report 
class AssetTransactionReportSerializer(serializers.ModelSerializer):
    class Meta:
        model = AssetTransactionReport
        fields = '__all__'
        extra_kwargs = {'file_name': {'required': True, 'allow_null': False, 'allow_blank': False}}   # v1.107.2 (QA 7/16) an empty body made a nameless report

class GratuityTableSerializer(serializers.ModelSerializer):
    class Meta:
        model = GratuityTable
        fields = '__all__'

    def validate(self, attrs):
        # v1.67.17: "To (years)" not above "From (years)" broke the database rule and the screen only said
        # "A value is out of range (valid range)" – say which field and why
        lo = attrs.get('minimum_value', getattr(self.instance, 'minimum_value', None))
        hi = attrs.get('maximum_value', getattr(self.instance, 'maximum_value', None))
        if lo is not None and hi is not None and hi <= lo:
            raise serializers.ValidationError({'maximum_value': ['"To (years)" must be more than "From (years)".'],
                                               'detail': '"To (years)" must be more than "From (years)" – e.g. 0 to 5, then 5 to 99.'})
        return super().validate(attrs)

class DocumentSerializer(serializers.ModelSerializer):
    # uploaded_by_name = serializers.CharField(source='uploaded_by.username', read_only=True)

    class Meta:
        model = Document
        fields = ['id', 'name', 'file', 'folder', 'uploaded_at']

    def to_internal_value(self, data):   # v1.62.0 people
        return super().to_internal_value(_data_uri_files(data, 'file'))


class FolderSerializer(serializers.ModelSerializer):
    subfolders = serializers.SerializerMethodField()
    documents = serializers.SerializerMethodField()
    path = serializers.ReadOnlyField()

    class Meta:
        model = Folder
        fields = [
            'id',
            'name',
            'path',
            'parent',
            'subfolders',
            'documents',
            'created_by',
            'created_at'
        ]

    def validate_parent(self, parent):
        """v1.106.8 fix (field check): a folder cannot be put inside itself or inside one of its own sub-folders – the folder list then
        looped for ever and the server stopped answering."""
        me = getattr(self, 'instance', None)
        if parent is not None and me is not None and getattr(me, 'pk', None):
            p, seen = parent, set()
            while p is not None and p.pk not in seen:
                if p.pk == me.pk:
                    raise serializers.ValidationError('A folder cannot be inside itself or inside one of its own sub-folders.')
                seen.add(p.pk)
                p = p.parent
        return parent

    def get_subfolders(self, obj):
        above = self.context.get('_folder_above') or frozenset()   # v1.106.8 fix a folder never nested inside itself (no endless nesting)
        if obj.pk in above:
            return []
        subfolders = obj.subfolders.all().order_by('name')
        return FolderSerializer(subfolders, many=True, context=dict(self.context, _folder_above=above | {obj.pk})).data

    def get_documents(self, obj):
        docs = obj.documents.all().order_by('-uploaded_at')
        return DocumentSerializer(docs, many=True, context=self.context).data

class BranchSerializer(serializers.ModelSerializer):
    from OrganisationManager.serializer import AnnouncementSerializer
    holidays = serializers.SerializerMethodField()
    policies = serializers.SerializerMethodField()  # Add this field
    branch_announcements = AnnouncementSerializer(many=True, read_only=True)
    branch_projects = ProjectSerializer(many=True, read_only=True)
    # v1.62.1 (user request 2 Nov): a new branch takes its setup from the branch chosen here (empty: the first branch)
    copy_setup_from = serializers.IntegerField(write_only=True, required=False, allow_null=True)
    copy_setup_none = serializers.BooleanField(write_only=True, required=False, default=False)

    class Meta:
        model = brnch_mstr
        fields = '__all__'

    def validate(self, attrs):   # v1.67.6 (setup) item 2: a branch never gets another currency than the company's
        attrs = super().validate(attrs)
        if (attrs.get('probation_period_days') or 0) < 0:   # v1.67.19 (field check): -5 days of probation was saved
            from Translations.i18n import tr
            raise serializers.ValidationError({'probation_period_days': tr('Probation (days): enter 0 or more.')})
        req = self.context.get('request')
        data = getattr(req, 'data', None) or {}
        for k in ('br_currency', 'currency', 'br_currency_id'):
            if k in data and data.get(k) not in (None, ''):
                from ZeoApps.branchinherit import currency_of_branch
                cur = currency_of_branch()
                if str(data.get(k)) not in (str(cur['id']), cur['code'], cur['name']):
                    from Translations.i18n import tr
                    raise serializers.ValidationError({k: tr('The branch currency is the company currency ({0}) and cannot be changed here.', cur['code'] or cur['name'])})
        return attrs

    def create(self, validated_data):
        from OrganisationManager.branch_setup import CHOICE, RESULT
        if not validated_data.get('br_country'):   # v1.106.9 (bulk test gap 30): a new branch had no country – the other branches' country, else UAE
            try:
                from django.db.models import Count
                from Core.models import cntry_mstr
                top = brnch_mstr.objects.exclude(br_country__isnull=True).values('br_country').annotate(n=Count('id')).order_by('-n').first()
                c = cntry_mstr.objects.filter(pk=top['br_country']).first() if top else None
                c = c or cntry_mstr.objects.filter(country_code__iexact='AE').first()
                if c is not None:
                    validated_data['br_country'] = c
            except Exception:   # noqa: BLE001
                pass
        src = validated_data.pop('copy_setup_from', None)
        none = validated_data.pop('copy_setup_none', False)
        t1 = CHOICE.set('none' if none else src)
        t2 = RESULT.set(None)
        try:
            obj = super().create(validated_data)
            obj._setup_copy = RESULT.get()
        finally:
            CHOICE.reset(t1)
            RESULT.reset(t2)
        return obj

    def update(self, instance, validated_data):
        validated_data.pop('copy_setup_from', None)
        validated_data.pop('copy_setup_none', None)
        return super().update(instance, validated_data)

    def validate_copy_setup_from(self, v):
        from Translations.i18n import tr
        if v not in (None, '') and not brnch_mstr.objects.filter(pk=v).exists():
            raise serializers.ValidationError(tr('That branch does not exist.'))
        return v

    def to_representation(self, obj):
        data = super().to_representation(obj)
        try:   # v1.67.6 (setup) item 2: the branch currency is the company's (read only)
            from ZeoApps.branchinherit import currency_of_branch
            c = self.context.setdefault('_zeo_currency', currency_of_branch())
            data['br_currency'], data['br_currency_name'] = c['id'], (f"{c['name']} ({c['code']})" if c['code'] else c['name'])
        except Exception:
            pass
        if getattr(obj, '_setup_copy', None) is not None:
            data['setup_copy'] = obj._setup_copy
        return data

    def get_holidays(self, obj):
        from calendars.serializer import HolidaySerializer  # Ensure correct import path
        # Fetch assigned holiday calendars for this branch
        assigned_holiday_calendars = assign_holiday.objects.filter(branch__in=[obj]).values_list('holiday_model', flat=True)
        holidays = holiday.objects.filter(calendar__in=assigned_holiday_calendars).order_by('start_date', 'id')   # v1.15.1: by date
        return HolidaySerializer(holidays, many=True).data
    
    def get_policies(self, obj):
        """Fetch company policies assigned to this branch."""
        # from OrganisationManager.serializer import CompanyPolicySerializer  # Import the serializer
        policies = obj.policies.all()  # Using related_name='policies' from CompanyPolicy model
        return CompanyPolicySerializer(policies, many=True, context={'request': self.context.get('request')}).data
    
    def get_branch_announcements(self, obj):
        announcements = obj.branch_announcements.filter(
            models.Q(expires_at__isnull=True) | models.Q(expires_at__gt=timezone.now())
        )
        return AnnouncementSerializer(announcements, many=True).data

class EscalationRuleSerializer(serializers.ModelSerializer):
    asset_type = serializers.PrimaryKeyRelatedField(
        source='workflow.asset_type',
        read_only=True
    )
    asset_type_name = serializers.CharField(
        source='workflow.asset_type.name',
        read_only=True
    )

    # ✅ FIX: ManyToMany must use many=True
    branch = serializers.PrimaryKeyRelatedField(
        source='workflow.branch',
        many=True,
        read_only=True
    )

    approver_name = serializers.CharField(
        source='approver.username',
        read_only=True
    )
    escalate_to_name = serializers.CharField(
        source='escalate_to.username',
        read_only=True
    )

    class Meta:
        model = AssetApprovalLevel
        fields = [
            'id',
            'level',
            'role',
            'asset_type',
            'asset_type_name',
            'approver',
            'approver_name',
            'branch',
            'escalate_to',
            'escalate_to_name',
            'escalate_after_days',
            'escalate_after_hours',
            'escalate_after_minutes',
        ]
        read_only_fields = [
            'level',
            'role',
            'approver',
            'asset_type',
            'branch',
            'asset_type_name',
            'approver_name',
            'escalate_to_name'
        ]
class UserBranchAccessSerializer(serializers.ModelSerializer):
    class Meta:
        model = UserBranchAccess
        fields = '__all__'
    def to_representation(self, instance):
            rep = super(UserBranchAccessSerializer, self).to_representation(instance)
            # Show names in response, but IDs remain for POST
            if instance.user:
                rep['user']=instance.user.username
            return rep
class BranchGeoFenceSerializer(serializers.ModelSerializer):
    class Meta:
        model = BranchGeoFence
        fields = '__all__'

    def validate_radius(self, v):   # v1.67.19 (field check): a radius of -5 metres was saved
        if v is not None and v <= 0:
            from Translations.i18n import tr
            raise serializers.ValidationError(tr('Radius (metres): enter more than 0.'))
        return v

    def to_representation(self, instance):   # v1.62.0 people: the geofence list shows branch names, type in words
        rep = super().to_representation(instance)
        try:
            rep['branch_names'] = ', '.join(b.branch_name for b in instance.branch.all())
            rep['employee_count'] = instance.employee.count()
            rep['location_type_label'] = instance.get_location_type_display() if instance.location_type else ''
        except Exception:
            pass
        return rep