"""v1.102.0 – 'zeoconnect-outbox' every 5 minutes: documents due to be sent again, and the status of handed-off documents."""
from celery import shared_task


@shared_task
def outbox(schema=None):
    from ZeoAdmin.tasks import _each
    from .services import poll
    return _each(poll, 'ZeoConnect_link', schema)
