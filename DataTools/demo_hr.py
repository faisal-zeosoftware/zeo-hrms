"""v1.105.0 – the workbook job "demo-hr": demo records of the HR modules that had none (Learning, Performance, Shift planner,
Workflows, Self-service, HR actions) – the REST viewsets (demo_drf) and the other screens (demo_apiview), in that order."""


from .demo_record import recording


@recording('hr')
def from_row(row):
    from . import demo_apiview, demo_drf
    from .demo_screens import chosen_apps
    keys = chosen_apps(row)
    if keys and 'hrms' not in keys:   # v1.105.0 "Only these apps" without HR: no HR records
        return {'preventive_jobs': 1, 'created': 0, 'flow': 0}
    a = demo_apiview.from_row(row)   # shifts first: the roster periods and requests use them
    b = demo_drf.from_row(row)
    return {'preventive_jobs': 1, 'created': a.get('created', 0) + b.get('created', 0), 'flow': a.get('flow', 0) + b.get('flow', 0)}
