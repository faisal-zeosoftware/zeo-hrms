from django.apps import AppConfig


class CoreConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'Core'
    def ready(self):
        import Core.signals
        from Core import number_guard   # v1.106.16 (QA 2/16) numbers no screen can mean are refused before a save
        number_guard.connect()
