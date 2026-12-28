from collections import Counter
from collections.abc import Iterable, Sequence
from datetime import date, time

import structlog
from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app import models, schemas
from app.core.exceptions import AppError
from app.models import Availability
from app.scheduler.infrastructure.operations import class_progress_maps
from app.services import grid_version_service, settings_service
from app.services.availability_matrix_service import blank_slots_by_resource
from app.services.scheduler_state_service import record_scheduler_change

logger = structlog.get_logger(__name__)


def _availability_snapshot(
    alternation_start: date | None, slots, lunch, *, submitted: bool
) -> dict:
    """JSON-safe state of a teacher grid for the scheduler change log."""
    return {
        "submitted": submitted,
        "alternation_start": alternation_start.isoformat() if alternation_start else None,
        "slots": sorted(
            ({"timeslot_id": int(t), "week": int(w), "score": int(sc)} for t, w, sc in slots),
            key=lambda item: (item["week"], item["timeslot_id"]),
        ),
        "lunch": sorted(
            (
                {"weekday": int(d), "week": int(w), "start_time": st.isoformat()}
                for d, w, st in lunch
            ),
            key=lambda item: (item["week"], item["weekday"]),
        ),
    }


async def _teacher_grid_state(
    db: AsyncSession, organization_id: int, teacher: models.Teacher, timeslot_ids: set[int]
) -> tuple[list[tuple[int, int, int]], list[tuple[int, int, object]]]:
    """Stored slot marks (in the visible grid) and lunch preferences of a teacher."""
    slot_rows = await db.execute(
        select(Availability.timeslot_id, Availability.week, Availability.score).where(
            Availability.organization_id == organization_id,
            Availability.teacher_id == teacher.id,
            Availability.timeslot_id.in_(timeslot_ids),
        )
    )
    lunch_rows = await db.execute(
        select(
            models.TeacherLunchPreference.weekday,
            models.TeacherLunchPreference.week,
            models.TeacherLunchPreference.start_time,
        ).where(
            models.TeacherLunchPreference.organization_id == organization_id,
            models.TeacherLunchPreference.teacher_id == teacher.id,
        )
    )
    return [tuple(row) for row in slot_rows.all()], [tuple(row) for row in lunch_rows.all()]


def _teaches_link(organization_id: int, teacher_id: int):
    """The teacher of the link, or the owner of one of its selected modules."""
    owns_a_module = (
        select(1)
        .where(
            models.class_subject_module.c.organization_id == organization_id,
            models.class_subject_module.c.class_subject_link_id == models.ClassSubjectLink.id,
            models.class_subject_module.c.teacher_id == teacher_id,
        )
        .exists()
    )
    return or_(models.ClassSubjectLink.teacher_id == teacher_id, owns_a_module)


async def _teacher_is_scheduled(db: AsyncSession, organization_id: int, teacher_id: int) -> bool:
    assignment_id = await db.scalar(
        select(models.ClassSubjectLink.id)
        .where(
            models.ClassSubjectLink.organization_id == organization_id,
            _teaches_link(organization_id, teacher_id),
        )
        .limit(1)
    )
    return assignment_id is not None


async def _get_teacher_or_404(
    db: AsyncSession, teacher_id: int, organization_id: int
) -> models.Teacher:
    teacher = await db.scalar(
        select(models.Teacher).where(
            models.Teacher.id == teacher_id,
            models.Teacher.organization_id == organization_id,
        )
    )
    if teacher is None:
        raise AppError(
            kind="not_found",
            code="resource_not_found",
            detail=f"Teacher {teacher_id} was not found in organization {organization_id}.",
        )
    return teacher


# ==========================================
#  FUNÇÕES ASSÍNCRONAS (Para usar na API/FastAPI)
# ==========================================


async def get_teachers_by_org(
    db: AsyncSession, organization_id: int, skip: int = 0, limit: int = 100
):
    """Return teachers with account data derived from their membership."""
    stmt = (
        select(
            models.Teacher,
            models.User.email,
            (
                models.OrganizationMembership.lifecycle_status
                == models.MembershipLifecycleStatus.active
            ).label("is_active"),
        )
        .join(
            models.OrganizationMembership,
            models.OrganizationMembership.id == models.Teacher.organization_membership_id,
        )
        .outerjoin(
            models.User,
            models.User.id == models.OrganizationMembership.account_id,
        )
        .where(models.Teacher.organization_id == organization_id)
        .options(selectinload(models.Teacher.subjects))
        .order_by(models.Teacher.name)
        .offset(skip)
        .limit(limit)
    )

    result = await db.execute(stmt)
    rows = result.all()

    final_list = []
    for teacher, user_email, is_active in rows:
        teacher.login_email = user_email
        teacher.email = user_email
        teacher.is_active = is_active
        final_list.append(teacher)

    return final_list


async def _grid_building_id(
    db: AsyncSession, organization_id: int, building_id: int | None
) -> int | None:
    """Explicit building must belong to the school and own a grid."""
    if building_id is None:
        return None
    building = await grid_version_service.resolve_grid_building(db, organization_id, building_id)
    return building.id


async def get_teacher_availability(
    db: AsyncSession,
    teacher_id: int,
    organization_id: int,
    on_date: date | None = None,
    building_id: int | None = None,
) -> schemas.TeacherAvailabilityRead:
    """Stored marks of a teacher in the visible grid; a blank timeslot has no entry."""
    teacher = await _get_teacher_or_404(db, teacher_id, organization_id)
    resolved = await grid_version_service.resolve_grid(
        db,
        organization_id,
        on_date or await grid_version_service.school_today(db, organization_id),
        building_id=await _grid_building_id(db, organization_id, building_id),
    )
    slots, lunch = await _teacher_grid_state(
        db, organization_id, teacher, {ts.id for ts in resolved.blocks}
    )
    state = _availability_snapshot(
        teacher.availability_alternation_start,
        slots,
        lunch,
        submitted=teacher.availability_submitted,
    )
    grid_settings = await settings_service.get_grid_settings(db, organization_id)
    return schemas.TeacherAvailabilityRead(
        submitted=teacher.availability_submitted,
        alternation_start=teacher.availability_alternation_start,
        slots=state["slots"],
        lunch=[
            {**item, "start_time": time.fromisoformat(item["start_time"])}
            for item in state["lunch"]
        ],
        lunch_window_start=grid_settings.lunch_window_start if grid_settings else None,
        lunch_window_end=grid_settings.lunch_window_end if grid_settings else None,
        lunch_min_duration_minutes=(
            grid_settings.lunch_min_duration_minutes if grid_settings else None
        ),
    )


async def write_teacher_availability(
    db: AsyncSession,
    organization_id: int,
    teachers: Sequence[models.Teacher],
    *,
    slots: Iterable[tuple[int, int, int, int]],
    lunch: Iterable[tuple[int, int, int, time]],
    alternation_start: date | None,
    delete_scope_timeslot_ids: set[int] | None = None,
    week_two_scope_timeslot_ids: set[int] | None = None,
) -> None:
    """Replace stored marks and lunch of these teachers, then mark them submitted.

    ``delete_scope_timeslot_ids=None`` removes every stored row of the teachers (all
    buildings). Otherwise only the years' visible timeslots are removed; when the
    alternation is cleared, week 2 rows go too (all of them unless
    ``week_two_scope_timeslot_ids`` narrows the removal).

    ``slots`` are ``(teacher_id, timeslot_id, week, score)`` rows and ``lunch`` are
    ``(teacher_id, weekday, week, start_time)`` rows.
    """
    teacher_ids = [teacher.id for teacher in teachers]
    if not teacher_ids:
        return
    scoped = Availability.teacher_id.in_(teacher_ids)
    delete_marks = delete(Availability).where(
        Availability.organization_id == organization_id, scoped
    )
    if delete_scope_timeslot_ids is not None:
        delete_marks = delete_marks.where(Availability.timeslot_id.in_(delete_scope_timeslot_ids))
    await db.execute(delete_marks)
    if alternation_start is None and delete_scope_timeslot_ids is not None:
        week_two = delete(Availability).where(
            Availability.organization_id == organization_id,
            Availability.teacher_id.in_(teacher_ids),
            Availability.week == 2,
        )
        if week_two_scope_timeslot_ids is not None:
            week_two = week_two.where(Availability.timeslot_id.in_(week_two_scope_timeslot_ids))
        await db.execute(week_two)
    await db.execute(
        delete(models.TeacherLunchPreference).where(
            models.TeacherLunchPreference.organization_id == organization_id,
            models.TeacherLunchPreference.teacher_id.in_(teacher_ids),
        )
    )
    mark_rows = [
        Availability(
            organization_id=organization_id,
            teacher_id=teacher_id,
            timeslot_id=timeslot_id,
            week=week,
            score=score,
        )
        for teacher_id, timeslot_id, week, score in slots
    ]
    if mark_rows:
        db.add_all(mark_rows)
    lunch_rows = [
        models.TeacherLunchPreference(
            organization_id=organization_id,
            teacher_id=teacher_id,
            weekday=weekday,
            week=week,
            start_time=start_time,
        )
        for teacher_id, weekday, week, start_time in lunch
    ]
    if lunch_rows:
        db.add_all(lunch_rows)
    for teacher in teachers:
        teacher.availability_submitted = True
        teacher.availability_alternation_start = alternation_start


async def set_teacher_availability(
    db: AsyncSession,
    teacher_id: int,
    payload: schemas.TeacherAvailabilityWrite,
    organization_id: int,
    changed_by_membership_id: int | None = None,
    on_date: date | None = None,
    building_id: int | None = None,
):
    """Replace the teacher grid (marks, alternation, lunch) and mark it submitted."""
    teacher = await _get_teacher_or_404(db, teacher_id, organization_id)
    active_resource = await _teacher_is_scheduled(db, organization_id, teacher_id)
    resolved = await grid_version_service.resolve_grid(
        db,
        organization_id,
        on_date or await grid_version_service.school_today(db, organization_id),
        building_id=await _grid_building_id(db, organization_id, building_id),
    )
    visible_ids = {slot.id for slot in resolved.blocks}
    keys = [(item.timeslot_id, item.week) for item in payload.slots]
    if len(keys) != len(set(keys)):
        raise AppError(
            kind="bad_request",
            code="duplicate_timeslot",
            detail=f"Teacher {teacher_id} submitted duplicate timeslots.",
        )
    if not {timeslot_id for timeslot_id, _ in keys} <= visible_ids:
        raise AppError(
            kind="bad_request",
            code="bad_request",
            detail=f"Teacher {teacher_id} submitted an invalid timeslot set.",
        )
    lunch_keys = [(item.weekday, item.week) for item in payload.lunch]
    if len(lunch_keys) != len(set(lunch_keys)):
        raise AppError(
            kind="bad_request",
            code="bad_request",
            detail=f"Teacher {teacher_id} submitted duplicate lunch preferences.",
        )

    before_slots, before_lunch = await _teacher_grid_state(
        db, organization_id, teacher, visible_ids
    )
    before = _availability_snapshot(
        teacher.availability_alternation_start,
        before_slots,
        before_lunch,
        submitted=teacher.availability_submitted,
    )
    await write_teacher_availability(
        db,
        organization_id,
        (teacher,),
        slots=((teacher_id, item.timeslot_id, item.week, item.score) for item in payload.slots),
        lunch=((teacher_id, item.weekday, item.week, item.start_time) for item in payload.lunch),
        alternation_start=payload.alternation_start,
        delete_scope_timeslot_ids=visible_ids,
        week_two_scope_timeslot_ids=visible_ids if building_id is not None else None,
    )
    await record_scheduler_change(
        db,
        organization_id,
        entity_type="TEACHER_AVAILABILITY",
        entity_id=teacher_id,
        operation=models.SchedulerStateChangeOperation.BULK_IMPORT,
        before=before,
        after=_availability_snapshot(
            payload.alternation_start,
            ((i.timeslot_id, i.week, i.score) for i in payload.slots),
            ((i.weekday, i.week, i.start_time) for i in payload.lunch),
            submitted=True,
        ),
        changed_by_membership_id=changed_by_membership_id,
        metadata={
            "item_count": len(payload.slots),
            **({"on_date": on_date.isoformat()} if on_date else {}),
        },
        active_resource=active_resource,
    )
    await db.flush()
    return {"status": "success", "count": len(payload.slots)}


# ==========================================
#  PRESENÇA DO PROFESSOR (regra da direção)
# ==========================================


async def get_teacher_presence(
    db: AsyncSession, teacher_id: int, organization_id: int
) -> schemas.TeacherPresence:
    """Lê a regra de presença de um professor dentro da organização autenticada."""
    teacher = await _get_teacher_or_404(db, teacher_id, organization_id)
    return schemas.TeacherPresence.from_teacher(teacher)


async def set_teacher_presence(
    db: AsyncSession,
    teacher_id: int,
    presence: schemas.TeacherPresence,
    organization_id: int,
    changed_by_membership_id: int | None = None,
) -> schemas.TeacherPresence:
    """Define a regra de presença e registra o impacto no motor (D15)."""
    teacher = await _get_teacher_or_404(db, teacher_id, organization_id)
    before = schemas.TeacherPresence.from_teacher(teacher).model_dump()
    teacher.lunch_required = presence.lunch_required
    teacher.minimum_presence_hours = presence.minimum_hours
    teacher.maximum_presence_gap_hours = presence.max_gap_hours
    after = schemas.TeacherPresence.from_teacher(teacher).model_dump()
    if before == after:
        # record_scheduler_change would log a NO_OP event even without a change.
        return schemas.TeacherPresence.from_teacher(teacher)
    active_resource = await _teacher_is_scheduled(db, organization_id, teacher_id)
    await record_scheduler_change(
        db,
        organization_id,
        entity_type="TEACHER_PRESENCE",
        entity_id=teacher_id,
        operation=models.SchedulerStateChangeOperation.UPDATE,
        before=before,
        after=after,
        changed_by_membership_id=changed_by_membership_id,
        active_resource=active_resource,
    )
    await db.flush()
    return schemas.TeacherPresence.from_teacher(teacher)


# ==========================================
#  PROGRESSO DO PROFESSOR (Visão Privada)
# ==========================================


async def get_teacher_progress(
    db: AsyncSession,
    teacher_id: int,
    organization_id: int,
) -> list[dict]:
    """
    Retorna o progresso curricular das disciplinas do professor
    nas turmas em que está assignado.

    Fonte de verdade: ClassSubjectLink (disciplinas atribuídas à turma
    com professor assignado).
    """
    from app.services.class_service import (
        _build_subject_with_progress,
        _selected_module_map,
        selected_class_modules,
    )

    teacher_query = select(models.Teacher.id).where(
        models.Teacher.id == teacher_id,
        models.Teacher.organization_id == organization_id,
    )
    teacher_result = await db.execute(teacher_query)
    if teacher_result.scalar_one_or_none() is None:
        return []

    # 1. Buscar todas as atribuições do professor às turmas
    links_query = (
        select(models.ClassSubjectLink)
        .join(models.Class, models.ClassSubjectLink.class_id == models.Class.id)
        .where(
            models.ClassSubjectLink.organization_id == organization_id,
            _teaches_link(organization_id, teacher_id),
            models.Class.organization_id == organization_id,
        )
        .options(
            selectinload(models.ClassSubjectLink.class_).selectinload(models.Class.course),
            selectinload(models.ClassSubjectLink.subject).selectinload(models.Subject.modules),
            selectinload(models.ClassSubjectLink.subject).joinedload(models.Subject.room_type),
        )
    )
    links_result = await db.execute(links_query)
    links = links_result.scalars().all()

    if not links:
        return []

    # 2. Agrupar links por turma
    classes_map: dict[int, dict] = {}
    class_ids = set()
    for link in links:
        if not link.class_ or not link.subject:
            continue
        class_ids.add(link.class_id)
        if link.class_id not in classes_map:
            classes_map[link.class_id] = {
                "class_id": link.class_id,
                "class_name": link.class_.name,
                "course_name": link.class_.course.name if link.class_.course else None,
                "grade_level": link.class_.grade_level,
                "subjects": [],
            }

    # 3. Buscar progresso de todas as turmas relevantes de uma vez
    progress_by_class: dict[int, dict[int, tuple[int, int]]] = {}
    if class_ids:
        # Use the same v1 accounting projection as the class dashboard.
        # Schools without curricular assignments keep the legacy ledger below.
        v1_progress_by_class = await class_progress_maps(db, organization_id, class_ids)
        legacy_class_ids: list[int] = []
        for class_id in sorted(class_ids):
            v1_progress = v1_progress_by_class.get(class_id)
            if v1_progress is None:
                legacy_class_ids.append(class_id)
            else:
                progress_by_class[class_id] = v1_progress
        if legacy_class_ids:
            progress_query = (
                select(
                    models.ProgressLedgerEntry.class_id,
                    models.ProgressLedgerEntry.module_id,
                    func.coalesce(func.sum(models.ProgressLedgerEntry.completed_minutes_delta), 0),
                    func.coalesce(func.sum(models.ProgressLedgerEntry.debt_minutes_delta), 0),
                )
                .where(
                    models.ProgressLedgerEntry.organization_id == organization_id,
                    models.ProgressLedgerEntry.class_id.in_(legacy_class_ids),
                )
                .group_by(
                    models.ProgressLedgerEntry.class_id,
                    models.ProgressLedgerEntry.module_id,
                )
            )
            progress_result = await db.execute(progress_query)
            for class_id, module_id, completed, debt in progress_result.all():
                progress_by_class.setdefault(class_id, {})[module_id] = (
                    int(completed),
                    int(debt),
                )

    # 4. Construir dados de disciplinas com progresso por turma
    selected_map = await _selected_module_map(db, organization_id, [link.id for link in links])
    for link in links:
        if not link.class_ or not link.subject:
            continue
        progress_map_for_class = progress_by_class.get(link.class_id, {})
        selected_modules = selected_class_modules(
            link.subject, selected_map.get(link.id, {}), link.teacher_id
        )
        subject_data = _build_subject_with_progress(
            link.subject, selected_modules, progress_map_for_class
        )
        classes_map[link.class_id]["subjects"].append(subject_data)

    # 5. Ordenar disciplinas alfabeticamente dentro de cada turma
    for class_data in classes_map.values():
        class_data["subjects"].sort(key=lambda s: s["name"])

    # 6. Retornar lista ordenada por nome da turma
    return sorted(classes_map.values(), key=lambda c: c["class_name"])


# ── Clerk Integration ─────────────────────────────────────────────


async def get_availability_heatmap(db: AsyncSession, organization_id: int) -> list[dict]:
    """Share of teachers available in each block of the visible grid.

    A teacher that submitted a grid and left the block blank is not available;
    a teacher that has not submitted is available everywhere.
    """
    total_teachers = await db.scalar(
        select(func.count(models.Teacher.id)).where(
            models.Teacher.organization_id == organization_id
        )
    )
    if not total_teachers:
        return []

    resolved = await grid_version_service.resolve_grid(
        db,
        organization_id,
        await grid_version_service.school_today(db, organization_id),
    )
    blank = await blank_slots_by_resource(
        db,
        organization_id,
        resource="teacher",
        timeslot_ids={block.id for block in resolved.blocks},
    )
    impossible_by_slot = Counter(slot_id for slots in blank.values() for slot_id in slots)

    heatmap = []
    for slot in sorted(resolved.blocks, key=lambda block: (block.day_of_week, block.start_time)):
        available_count = max(0, total_teachers - impossible_by_slot.get(slot.id, 0))
        heatmap.append(
            {
                "timeslot_id": slot.id,
                "day_of_week": slot.day_of_week,
                "start_time": str(slot.start_time),
                "total_teachers": total_teachers,
                "available_count": available_count,
                "availability_ratio": available_count / total_teachers,
            }
        )
    return heatmap
