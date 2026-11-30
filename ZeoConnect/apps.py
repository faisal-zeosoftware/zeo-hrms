from django.apps import AppConfig


class ZeoConnectConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'ZeoConnect'
    verbose_name = 'Integrations'

    def ready(self):
        from . import signals
        signals.connect()
