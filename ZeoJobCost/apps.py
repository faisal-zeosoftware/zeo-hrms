from django.apps import AppConfig


class ZeoJobCostConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'ZeoJobCost'
    verbose_name = 'Job Costing'

    def ready(self):
        from . import app  # noqa: F401
        from . import signals
        signals.connect()
