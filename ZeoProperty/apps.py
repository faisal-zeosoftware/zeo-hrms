from django.apps import AppConfig


class ZeoPropertyConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'ZeoProperty'
    verbose_name = 'Property'

    def ready(self):
        from . import app  # noqa: F401
        from .void_reversal import install   # v1.106.13 (QA 5/16) a voided bill reverses its Accounting entry, however it is voided
        install()
