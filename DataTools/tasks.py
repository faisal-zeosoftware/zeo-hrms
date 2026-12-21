"""v1.62.0 workbook – the data workbook check / load runs in a Celery worker when one answers (DataTools/workbook_jobs.py)."""
from celery import shared_task

from zeo.fair import fair_task


@shared_task(ignore_result=True, acks_late=False, time_limit=6 * 3600, soft_time_limit=None)
@fair_task(0)   # v1.107.2 (QA 10/16 – cloud) a company's share of the bulk workers (zeo/fair.py)
def run_workbook(schema, run_id):
    from .workbook_jobs import execute
    execute(schema, run_id)


@shared_task(ignore_result=True, acks_late=False, time_limit=6 * 3600, soft_time_limit=None)
@fair_task(0)
def run_import(schema, token):
    """v1.79.1 a large list import in the background (DataTools/import_jobs.py)."""
    from .import_jobs import execute
    execute(schema, token)


@shared_task(ignore_result=True, acks_late=False, time_limit=6 * 3600, soft_time_limit=None)
@fair_task(0)
def run_data_export(schema, pk):
    """v1.105.4 Masters › Data exports – the export file in the background (DataTools/data_export.py)."""
    from .data_export import run
    run(schema, pk)
