from django.apps import AppConfig


class ZeoSalesConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'ZeoSales'
    verbose_name = 'Sales'

    def ready(self):
        from . import app  # noqa: F401
        from . import signals  # noqa: F401  (v1.89.0 payslips → commission statements paid)
