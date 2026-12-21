from celery import shared_task
from django_tenants.utils import schema_context
from django.utils import timezone
from .models import AssetApproval,AssetApprovalLevel,AssetEmailTemplate,AssetNotification
from EmpManagement .models import RequestNotification
import logging
from django_tenants.utils import schema_context
logger = logging.getLogger(__name__)
from EmpManagement .utils import get_employee_context,send_notification_email

@shared_task
def asset_escalate_approval_task(approval_id, schema_name):
    """
    Automatically escalates a pending approval when its escalation time expires.
    """
    from django.db import connection

    with schema_context(schema_name):
        try:
            approval = AssetApproval.objects.get(id=approval_id)

            # Skip if approval already handled
            if approval.status != AssetApproval.PENDING or approval.escalated:
                return

            # Find escalation rule
            level_rule = AssetApprovalLevel.objects.filter(
                workflow__asset_type=approval.asset_request.asset_type,  # v1.7.0: was asset_type= (FieldError)
                workflow__branch=approval.asset_request.employee.emp_branch_id,
                level=approval.level
            ).first()
            if level_rule is None:   # v1.106.10: the fallback workflow (another branch's) the request used when its branch has none
                from .models import AssetApprovalWorkflow
                wf = AssetApprovalWorkflow.objects.filter(asset_type=approval.asset_request.asset_type).first()
                level_rule = wf.asset_levels.filter(level=approval.level).first() if wf else None

            if not level_rule or not level_rule.escalate_to:
                return  # No escalation rule defined

            old_approver = approval.approver
            new_approver = level_rule.escalate_to

            # 🔥 Mark current approval as escalated
            approval.status = AssetApproval.ESCALATED
            approval.note = f"Escalated to {new_approver.username}"
            approval.escalated = True
            approval.escalated_at = timezone.now()
            approval.save()

            # 🔥 Create a new approval entry for the escalated user
            new_approval = AssetApproval.objects.create(
                asset_request=approval.asset_request,
                approver=new_approver,
                role=approval.role,
                level=approval.level,
                status=AssetApproval.PENDING,
                note=f"Escalated from {old_approver.username}",
                is_escalation=True,
                created_by=old_approver,
            )

            # Send escalation notification email
            send_notification_email(
                user=new_approver,
                employee=None,
                message=f"This request has been escalated to you for approval: {approval.asset_request.asset_type.name}",
                template_type="asset_created",  # v1.106.9 (M4): a type the template screen offers
                context={
                    **get_employee_context(approval.asset_request.employee),
                    'asset_type': approval.asset_request.asset_type.name,
                    'doc_number': getattr(approval.asset_request, 'document_number', '') or '',   # v1.106.10
                    'reason': approval.asset_request.reason,
                },
                email_template_model=AssetEmailTemplate,
                notification_model=AssetNotification   # v1.106.10: was the general-request notice list
            )

            print(f"⚡ Escalation triggered for {approval.asset_request.asset_type} → {new_approver.username}")

        except AssetApproval.DoesNotExist:
            print(f"⚠️ Approval {approval_id} not found for escalation.")


@shared_task
def announcements_due():
    """v1.107.2 (QA 8/16): every 15 minutes – the announcements whose time has come get their bells and e-mails (once)."""
    from django_tenants.utils import get_tenant_model
    from ZeoApps.scheduling import hr_off
    out = {}
    for t in get_tenant_model().objects.exclude(schema_name__in=hr_off()):
        with schema_context(t.schema_name):
            try:
                from .announcements import send_due
                out[t.schema_name] = send_due()
            except Exception:   # noqa: BLE001 – one company never stops the others
                logging.getLogger(__name__).exception('announcements_due %s', t.schema_name)
    return out
