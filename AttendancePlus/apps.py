from django.apps import AppConfig


class AttendancePlusConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'AttendancePlus'
    verbose_name = 'Attendance Plus (rules, punches, devices, kiosks, corrections) v1.12.0'

    def ready(self):
        # v1.106.13 (QA 7/16) device punches kept for a PIN no employee had are saved when the PIN mapping or the employee is added
        from django.db.models.signals import post_save
        from .signals_v1_106_13 import mapping_saved, employee_saved
        from django.apps import apps
        try:
            post_save.connect(mapping_saved, sender=apps.get_model('calendars', 'EmployeeMachineMapping'), dispatch_uid='attplus-unmatched-map')
            post_save.connect(employee_saved, sender=apps.get_model('EmpManagement', 'emp_master'), dispatch_uid='attplus-unmatched-emp')
        except LookupError:
            pass
