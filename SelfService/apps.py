from django.apps import AppConfig


class SelfServiceConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'SelfService'
    verbose_name = 'Employee self service (v1.13.0)'

    def ready(self):
        from .models import _connect_doc_letters   # F36
        _connect_doc_letters()
