from django.apps import AppConfig


class ZeoPOSConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'ZeoPOS'
    verbose_name = 'POS'

    def ready(self):
        from . import app  # noqa: F401
