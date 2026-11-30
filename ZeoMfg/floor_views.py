"""v1.97.0 the shop floor screen and the planning screen (Gantt) – API of /zeo-manufacturing/api/floor/… and /api/planning/…

The tablet is signed in as a ZEO user with a Manufacturing role (shop floor); each operator then signs in on it with a PIN and the
time logs, steps and output are theirs (the token of the PIN sign-in goes with every call as "op_token")."""
from datetime import date, timedelta

from rest_framework.response import Response

from zeo.appkit.engine import AppError, guard, today
from zeo.appkit.views import Base

from . import floor as FL
from .models import MfgFile, OperationLine, OperationStep, ShopOperator, StepResult, WorkCentre

FLOOR = ('mfg_manager', 'mfg_planner', 'mfg_operator')
PLAN = ('mfg_manager', 'mfg_planner')
VIEW = ('mfg_manager', 'mfg_planner', 'mfg_operator', 'mfg_viewer')


def _can(app, request, roles=FLOOR):
    if not (app.is_admin(request) or app.any(request, *roles)):
        raise AppError('You have no access to the shop floor of Manufacturing.', status=403)


def _run(fn):
    try:
        return fn()
    except FL.S.MfgError as e:
        raise AppError(e.message, e.field)


def _data(request):
    d = request.data if hasattr(request, 'data') else {}
    return d if isinstance(d, dict) else {}


def _op(pk):
    op = OperationLine.objects.filter(pk=pk).select_related('order__product', 'work_centre', 'machine').first()
    if op is None:
        raise AppError('Operation not found.', status=404)
    return op


class FloorHomeView(Base):
    """GET – the work centres and the operators who can sign in"""
    @guard
    def get(self, request):
        _can(self.app, request)
        wcs = [{'id': w.pk, 'code': w.code, 'name': w.name, 'open': OperationLine.objects.filter(work_centre=w, done=False, order__status__in=FL.OPEN).count()}
               for w in WorkCentre.objects.filter(is_active=True)]
        ops = [{'id': s.pk, 'name': str(s), 'has_pin': bool(s.pin_hash), 'locked': s.locked}
               for s in ShopOperator.objects.filter(is_active=True).select_related('employee')]
        return Response({'work_centres': wcs, 'operators': ops, 'qc_block': FL.S.settings().qc_block})


class FloorSignInView(Base):
    """POST {operator, pin} or {badge} → {token, operator}"""
    @guard
    def post(self, request):
        _can(self.app, request)
        d = _data(request)
        tok, sop = _run(lambda: FL.sign_in(d.get('operator'), d.get('pin', ''), d.get('badge', '')))
        return Response({'token': tok, 'operator': {'id': sop.pk, 'name': str(sop), 'employee': sop.employee_id}})


class FloorQueueView(Base):
    """GET ?work_centre=ID – the open operations there"""
    @guard
    def get(self, request):
        _can(self.app, request)
        wc = WorkCentre.objects.filter(pk=request.query_params.get('work_centre') or 0).first()
        if wc is None:
            raise AppError('Choose the work centre.', 'work_centre', status=404)
        return Response({'work_centre': str(wc), 'operations': FL.queue(wc)})


class FloorOpView(Base):
    """GET – the operation with its steps; POST {do: start|pause|finish|step|alert, op_token, …}"""
    @guard
    def get(self, request, pk):
        _can(self.app, request)
        tok = request.query_params.get('op_token', '')
        sop = None
        if tok:
            try:
                sop = FL.operator_of(tok)
            except FL.S.MfgError:
                sop = None
        return Response(FL.op_detail(_op(pk), sop))

    @guard
    def post(self, request, pk):
        _can(self.app, request)
        d = _data(request)
        op = _op(pk)
        sop = _run(lambda: FL.operator_of(d.get('op_token', '')))
        do = d.get('do', '')
        msg = ''
        if do == 'start':
            _run(lambda: FL.floor_start(op, sop, d.get('machine') or None, request.user))
            msg = f'{op.seq} {op.name} started by {sop}.'
        elif do in ('pause', 'finish'):
            sn = [x.strip() for x in str(d.get('serials') or '').replace(',', '\n').splitlines() if x.strip()]
            lg, made = _run(lambda: FL.floor_stop(op, sop, d.get('good') or 0, d.get('reject') or 0, d.get('down') or 0, do == 'finish', d.get('produce'),
                                                  d.get('scrap'), d.get('lot') or '', sn, request.user))
            msg = (f'{op.seq} {op.name} finished' if do == 'finish' else 'Paused') + f' – {FL.n(lg.run_min)} minutes.'
            if made is not None:
                op.order.refresh_from_db()
                msg += f' Output reported: {FL.n(op.order.done_qty)} of {FL.n(op.order.qty)}' + (f', lot {op.order.lot}.' if op.order.lot else '.')
        elif do == 'step':
            st = OperationStep.objects.filter(pk=d.get('step') or 0).first()
            if st is None:
                raise AppError('Step not found.', 'step', status=404)
            ok = d.get('ok')
            ok = None if ok in (None, '') else (ok in (True, 'true', '1', 1, 'yes'))
            r, alert = _run(lambda: FL.record_step(op, st, d.get('value'), ok, d.get('text', ''), sop.employee, request.user))
            msg = (f'{st.title}: done.' if r.ok else f'{st.title}: failed.') + (f' Quality alert {alert.number} raised.' if alert else '')
            return Response({'message': msg, 'result': r.pk, 'ok': r.ok, 'detail': FL.op_detail(_op(pk), sop)})
        elif do == 'alert':
            title = str(d.get('title') or '').strip()
            if not title:
                raise AppError('Say what is wrong.', 'title')
            a = _run(lambda: FL.raise_alert(title, order=op.order, operation=op, description=d.get('text', ''), raised_by=str(sop), user=request.user,
                                            priority=d.get('priority') or 'high'))
            msg = f'Quality alert {a.number} raised' + (f' – team {a.team}.' if a.team_id else '.')
        else:
            raise AppError('Unknown action.', 'do')
        return Response({'message': msg, 'detail': FL.op_detail(_op(pk), sop)})


class FloorPhotoView(Base):
    """POST multipart {file, op_token} – the photo of a step result"""
    @guard
    def post(self, request, pk):
        _can(self.app, request)
        sop = _run(lambda: FL.operator_of(request.data.get('op_token', '')))
        r = StepResult.objects.filter(pk=pk).select_related('step').first()
        if r is None:
            raise AppError('Record the step first.', status=404)
        f = request.FILES.get('file')
        if f is None:
            raise AppError('Choose the photo.', 'file')
        if f.size > 15 * 1024 * 1024:
            raise AppError('The photo is larger than 15 MB.', 'file')
        if not (f.content_type or '').startswith('image/'):
            raise AppError('Send an image.', 'file')
        MfgFile.objects.create(model='stepresult', object_id=r.pk, file=f, name=f.name[:255], size=f.size, uploaded_by=request.user, note=f'by {sop}'[:255])
        return Response({'message': 'Photo added.', 'detail': FL.op_detail(r.operation, sop)})


def _dates(q):
    try:
        a = date.fromisoformat(q.get('from') or '')
    except ValueError:
        a = today() - timedelta(days=today().weekday())
    try:
        b = date.fromisoformat(q.get('to') or '')
    except ValueError:
        b = a + timedelta(days=13)
    if (b - a).days > 92:
        b = a + timedelta(days=92)
    return a, b


class PlanningView(Base):
    """GET ?from&to&group=resource|role|project – the Gantt rows; POST {do: assign|publish|copy_week|move, …}"""
    @guard
    def get(self, request):
        _can(self.app, request, VIEW)
        a, b = _dates(request.query_params)
        g = request.query_params.get('group') or 'resource'
        return Response({'from': a.isoformat(), 'to': b.isoformat(), 'group': g, 'rows': FL.gantt(a, b, g),
                         'resources': [{'id': r.pk, 'name': str(r)} for r in FL.PlanResource.objects.filter(is_active=True)],
                         'can_plan': self.app.is_admin(request) or self.app.any(request, *PLAN)})

    @guard
    def post(self, request):
        _can(self.app, request, PLAN)
        d = _data(request)
        a, b = _dates(d)
        do = d.get('do')
        if do == 'assign':
            done, left = _run(lambda: FL.auto_assign(a, b))
            return Response({'message': f'{len(done)} open shift(s) assigned; {len(left)} left open – no one of the role is free then.'})
        if do == 'publish':
            k, told = _run(lambda: FL.publish(a, b, request.user))
            return Response({'message': f'{k} shift(s) published; {told} employee(s) told.'})
        if do == 'copy_week':
            made = _run(lambda: FL.copy_week(a, request.user))
            return Response({'message': f'{len(made)} shift(s) copied to the next week.'})
        if do == 'move':   # a shift to another resource (or open)
            sl = FL.PlanSlot.objects.filter(pk=d.get('slot') or 0).first()
            if sl is None:
                raise AppError('Shift not found.', status=404)
            sl.resource = FL.PlanResource.objects.filter(pk=d.get('resource') or 0).first()
            _run(lambda: FL.check_slot(sl))
            sl.save(update_fields=['resource', 'hours'])
            return Response({'message': f'Shift given to {sl.resource or "no one (open)"}.'})
        raise AppError('Unknown action.', 'do')
