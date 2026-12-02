"""v1.99.0 the Job costing tab on the Projects project page: the job's dashboard by project id (404 when the project has no job or Job Costing is off)."""
from django.http import Http404
from rest_framework.response import Response

from zeo.appkit.engine import guard, jsonable
from zeo.appkit.views import Base

from .app import ALL, app


class ProjectJobView(Base):
    app = app

    @guard
    def get(self, request, pid):
        from . import services as S
        from .models import JobProfile
        # v1.106.5 a project without a job (or Job Costing off): no content – the Projects page asked on every opening and got "404 not found"
        from rest_framework import status as _st
        if not app.activated():
            return Response(status=_st.HTTP_204_NO_CONTENT)
        job = JobProfile.objects.filter(project_id=pid).first()
        if job is None or not app.any(request, *ALL):
            return Response(status=_st.HTTP_204_NO_CONTENT)
        from .phase6 import job_dashboard
        out = job_dashboard(job)
        out['job_id'], out['number'], out['page'] = job.pk, job.number, app.page + f'r/job/{job.pk}'
        return Response(jsonable(out))
