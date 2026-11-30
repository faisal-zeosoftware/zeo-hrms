from django.apps import AppConfig


class ZeoGarageConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'ZeoGarage'
    verbose_name = 'Garage'

    def ready(self):
        from . import app  # noqa: F401
