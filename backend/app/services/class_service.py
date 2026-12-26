import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import and_, delete, func, select
from sqlalchemy import update as sql_update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, selectinload

from app import models, schemas
from app.core.exceptions import AppError
from app.scheduler.domain.class_curriculum import orders_for_added_modules, own_orders_are_valid
from app.scheduler.infrastructure import jobs as scheduler_jobs
from app.scheduler.infrastructure.class_modules import effective_module
from app.scheduler.infrastructure.curriculum import (
    project_with_moved_debt,
    sync_curricular_projection,
)
from app.scheduler.infrastructure.occurrences import (
    annul_retired_module_debt,
    load_open_debt_by_module,
)
from app.scheduler.infrastructure.operations import (
    adjust_class_progress,
    class_progress_map,
    lock_school_year_state,
)
from app.scheduler.infrastructure.planned_credit import settle_past_lessons
from app.scheduler.infrastructure.progress import load_given_by_module
from app.services import (
    building_service,
    external_codes,
    joint_lesson_policy,
    joint_lesson_service,
    opening_hours_service,
    resource_removal,
    role_service,
)
from app.services.scheduler_state_service import SchedulerStateService, record_scheduler_change

OwnValues = tuple[int | None, int | None, int | None]  # teacher, minutes, order

# A disciplina de uma ligação com os módulos e o tipo da escola, em bloco.
_LINK_SUBJECT_OPTIONS = (
    selectinload(models.ClassSubjectLink.subject).selectinload(models.Subject.modules),
    selectinload(models.ClassSubjectLink.subject).joinedload(models.Subject.room_type),
)


def _class_demand_snapshot(item: models.Class) -> dict:
    return {
        "size": item.size,
        "start_year": item.start_year,
        "end_year": item.end_year,
        "grade_level": item.grade_level,
        "course_id": item.course_id,
        "is_archived": item.is_archived,
        "home_room_id": item.home_room_id,
        "building_id": item.building_id,
    }


def _class_subject_snapshot(
    link: models.ClassSubjectLink, module_ids, module_values: dict | None = None
) -> dict:
    snapshot = {
        "class_id": link.class_id,
        "subject_id": link.subject_id,
        "grade_level": link.grade_level,
        "teacher_id": link.teacher_id,
        "module_ids": sorted(module_ids),
    }
    # Own teacher, hours and order of each module; absent when the class inherits all.
    own = {
        str(module_id): list(values)
        for module_id, values in sorted((module_values or {}).items())
        if any(value is not None for value in values)
    }
    if own:
        snapshot["module_values"] = own
    return snapshot


async def _load_link_module_ids(db: AsyncSession, organization_id: int, link_id: int) -> list[int]:
    rows = await db.execute(
        select(models.class_subject_module.c.module_id)
        .where(
            models.class_subject_module.c.organization_id == organization_id,
            models.class_subject_module.c.class_subject_link_id == link_id,
        )
        .order_by(models.class_subject_module.c.module_id)
    )
    return [row[0] for row in rows.all()]


async def _replace_link_modules(
    db: AsyncSession, organization_id: int, link_id: int, module_ids: list[int]
) -> None:
    """Change the selection and keep the own teacher, hours and order of the modules that stay."""
    selection = models.class_subject_module
    current = set(await _load_link_module_ids(db, organization_id, link_id))
    removed = current - set(module_ids)
    if removed:
        await db.execute(
            delete(selection).where(
                selection.c.organization_id == organization_id,
                selection.c.class_subject_link_id == link_id,
                selection.c.module_id.in_(removed),
            )
        )
    added = [module_id for module_id in module_ids if module_id not in current]
    if added:
        await db.execute(
            selection.insert().values(
                [
                    {
                        "organization_id": organization_id,
                        "class_subject_link_id": link_id,
                        "module_id": module_id,
                    }
                    for module_id in added
                ]
            )
        )


# --- HELPERS INTERNOS ---
async def _joint_group_for_link(db: AsyncSession, organization_id: int, link_id: int) -> int | None:
    return await db.scalar(
        select(models.joint_lesson_group_member.c.group_id).where(
            models.joint_lesson_group_member.c.organization_id == organization_id,
            models.joint_lesson_group_member.c.class_subject_link_id == link_id,
        )
    )


async def _joint_module_ids(db: AsyncSession, organization_id: int, group_id: int) -> list[int]:
    rows = await db.execute(
        select(models.joint_lesson_group_module.c.module_id).where(
            models.joint_lesson_group_module.c.organization_id == organization_id,
            models.joint_lesson_group_module.c.group_id == group_id,
        )
    )
    return [row[0] for row in rows.all()]


async def _joint_member_link_ids(
    db: AsyncSession, organization_id: int, group_id: int
) -> list[int]:
    rows = await db.execute(
        select(models.joint_lesson_group_member.c.class_subject_link_id).where(
            models.joint_lesson_group_member.c.organization_id == organization_id,
            models.joint_lesson_group_member.c.group_id == group_id,
        )
    )
    return [row[0] for row in rows.all()]


async def _get_class_by_org(db: AsyncSession, class_id: int, organization_id: int):
    """Busca uma turma por id + organization_id (isolamento de tenant)."""
    result = await db.execute(
        select(models.Class).where(
            models.Class.id == class_id, models.Class.organization_id == organization_id
        )
    )
    return result.scalars().first()


async def _active_room_of_school(db: AsyncSession, room_id: int, organization_id: int):
    """Sala ativa da escola; outra escola, arquivada ou um id de tipo dão 404."""
    room = await db.scalar(
        select(models.Room).where(
            models.Room.id == room_id,
            models.Room.organization_id == organization_id,
            models.Room.is_archived.is_(False),
        )
    )
    if room is None:
        raise AppError(
            kind="not_found",
            code="resource_not_found",
            detail=f"Room {room_id} was not found in organization {organization_id}.",
            public_context={"resource": "room"},
        )
    return room


async def _get_course_by_org(db: AsyncSession, course_id: int, organization_id: int):
    result = await db.execute(
        select(models.Course).where(
            models.Course.id == course_id, models.Course.organization_id == organization_id
        )
    )
    return result.scalars().first()


async def _get_class_by_course_and_org(
    db: AsyncSession, class_id: int, course_id: int, organization_id: int
):
    result = await db.execute(
        select(models.Class).where(
            models.Class.id == class_id,
            models.Class.course_id == course_id,
            models.Class.organization_id == organization_id,
        )
    )
    return result.scalars().first()


@dataclass(frozen=True)
class _ClassModule:
    """A selected module with the hours and order of its class.

    A value the class did not set inherits the catalogue.
    """

    id: int
    name: str
    code: str | None
    hours_total: float
    order: int
    teacher_id: int | None = None


async def _selected_module_map(
    db: AsyncSession, organization_id: int, link_ids: list[int]
) -> dict[int, dict[int, tuple[int | None, int | None, int | None]]]:
    """Módulos marcados por ligação turma-disciplina, numa só consulta.

    Cada módulo traz as horas (minutos), a ordem e o professor próprios da turma, ou ``None``.
    """
    if not link_ids:
        return {}
    result = await db.execute(
        select(
            models.class_subject_module.c.class_subject_link_id,
            models.class_subject_module.c.module_id,
            models.class_subject_module.c.required_minutes,
            models.class_subject_module.c.order,
            models.class_subject_module.c.teacher_id,
        ).where(
            models.class_subject_module.c.organization_id == organization_id,
            models.class_subject_module.c.class_subject_link_id.in_(link_ids),
        )
    )
    selected: dict[int, dict[int, tuple[int | None, int | None, int | None]]] = {}
    for link_id, module_id, minutes, order, teacher_id in result.all():
        selected.setdefault(link_id, {})[module_id] = (minutes, order, teacher_id)
    return selected


def selected_class_modules(
    subject: models.Subject,
    selection: dict[int, tuple[int | None, int | None, int | None]],
    link_teacher_id: int | None = None,
) -> list[_ClassModule]:
    """The selected modules of a subject with the hours, order and teacher of the class."""
    modules = []
    for module in subject.modules:
        if module.id not in selection:
            continue
        minutes, order, teacher_id = selection[module.id]
        modules.append(
            _ClassModule(
                id=module.id,
                name=module.name,
                code=module.code,
                hours_total=(module.required_minutes if minutes is None else minutes) / 60,
                order=module.order if order is None else order,
                teacher_id=link_teacher_id if teacher_id is None else teacher_id,
            )
        )
    return modules


async def _subject_catalogue_with_selection(
    db: AsyncSession, organization_id: int, links: list[models.ClassSubjectLink]
) -> tuple[dict[int, list[models.Module]], dict[int, dict[int, OwnValues]]]:
    """Módulos de cada disciplina e valores próprios por ligação, numa só consulta.

    O ``outerjoin`` devolve o catálogo e as linhas marcadas juntos, para que a
    contagem de consultas não cresça com o número de disciplinas. Um módulo marcado
    traz o professor, as horas e a ordem próprios (``None`` quando herda).
    """
    if not links:
        return {}, {}
    subject_ids = [link.subject_id for link in links]
    link_ids = [link.id for link in links]
    selection = models.class_subject_module
    rows = await db.execute(
        select(
            models.Module,
            selection.c.class_subject_link_id,
            selection.c.teacher_id,
            selection.c.required_minutes,
            selection.c.order,
        )
        .outerjoin(
            selection,
            and_(
                selection.c.organization_id == models.Module.organization_id,
                selection.c.module_id == models.Module.id,
                selection.c.class_subject_link_id.in_(link_ids),
            ),
        )
        .where(
            models.Module.organization_id == organization_id,
            models.Module.subject_id.in_(subject_ids),
        )
        .order_by(models.Module.subject_id, models.Module.order)
    )
    modules_by_subject: dict[int, list[models.Module]] = {}
    own_by_link: dict[int, dict[int, OwnValues]] = {}
    for module, selected_link_id, teacher_id, minutes, order in rows.all():
        modules_by_subject.setdefault(module.subject_id, []).append(module)
        if selected_link_id is not None:
            own_by_link.setdefault(selected_link_id, {})[module.id] = (teacher_id, minutes, order)
    return modules_by_subject, own_by_link


async def _teachers_by_id(
    db: AsyncSession, organization_id: int, teacher_ids: set[int]
) -> dict[int, models.Teacher]:
    """The teachers of the school with these ids, in one statement (membership is joined)."""
    if not teacher_ids:
        return {}
    teachers = await db.scalars(
        select(models.Teacher).where(
            models.Teacher.organization_id == organization_id,
            models.Teacher.id.in_(teacher_ids),
        )
    )
    return {teacher.id: teacher for teacher in teachers}


def _teacher_is_active(teacher: models.Teacher) -> bool:
    """W02: the same test the module owner gets when it is set."""
    membership = teacher.organization_membership
    return (
        membership.lifecycle_status == models.MembershipLifecycleStatus.active
        and membership.can_teach
    )


def _teacher_fields(teacher: models.Teacher | None) -> dict:
    """Name and active flag of the teacher of a module, or ``None`` for a module without one."""
    return {
        "teacher_name": teacher.name if teacher else None,
        "teacher_is_active": _teacher_is_active(teacher) if teacher else None,
    }


# --- ASYNC (API) ---
async def get_classes_by_org(db: AsyncSession, organization_id: int):
    # Ordenar por nome
    result = await db.execute(
        select(models.Class)
        .where(
            models.Class.organization_id == organization_id,
            models.Class.is_archived.is_(False),
        )
        .order_by(models.Class.name)
    )
    return result.scalars().all()


async def get_classes_by_course(db: AsyncSession, course_id: int, organization_id: int):
    query = (
        select(models.Class)
        .where(
            models.Class.course_id == course_id,
            models.Class.organization_id == organization_id,
            models.Class.is_archived.is_(False),
        )
        .order_by(models.Class.grade_level, models.Class.name)
    )
    result = await db.execute(query)
    return result.scalars().all()


async def create_class_in_course(
    db: AsyncSession,
    course_id: int,
    item: schemas.ClassCreateInCourse,
    organization_id: int,
    changed_by_membership_id: int | None = None,
):
    db_course = await _get_course_by_org(db, course_id, organization_id)
    if not db_course:
        raise AppError(
            kind="not_found",
            code="resource_not_found",
            detail=f"Course {course_id} was not found in organization {organization_id}.",
        )
    if db_course.is_archived:
        raise AppError(
            kind="bad_request",
            code="bad_request",
            detail=f"Course {course_id} is archived and cannot receive new classes.",
        )

    await external_codes.ensure_code_free(db, models.Class, organization_id, item.external_code)
    building = await building_service.resolve_building(db, organization_id, item.building_id)
    db_item = models.Class(
        **item.model_dump(exclude={"building_id"}),
        building_id=building.id,
        course_id=course_id,
        organization_id=organization_id,
    )
    db.add(db_item)
    await db.flush()
    await record_scheduler_change(
        db,
        organization_id,
        entity_type="CLASS_DEMAND",
        entity_id=db_item.id,
        operation=models.SchedulerStateChangeOperation.CREATE,
        before=None,
        after=_class_demand_snapshot(db_item),
        changed_by_membership_id=changed_by_membership_id,
        active_resource=not db_item.is_archived,
    )
    await db.flush()
    await db.refresh(db_item)
    return db_item


async def update_class_in_course(
    db: AsyncSession,
    course_id: int,
    class_id: int,
    class_in: schemas.ClassUpdateInCourse,
    organization_id: int,
    changed_by_membership_id: int | None = None,
):
    db_class = await _get_class_by_course_and_org(db, class_id, course_id, organization_id)
    if not db_class:
        raise AppError(
            kind="not_found",
            code="resource_not_found",
            detail=f"Class {class_id} was not found in course {course_id}.",
        )
    if db_class.is_archived:
        raise AppError(
            kind="bad_request",
            code="bad_request",
            detail=f"Class {class_id} is archived and cannot be edited.",
        )
    update_data = class_in.model_dump(exclude_unset=True)
    if "building_id" in update_data:
        if update_data["building_id"] is None:
            raise AppError(
                kind="validation",
                code="bad_request",
                detail="Class building cannot be empty.",
            )
        building = await building_service.resolve_building(
            db, organization_id, update_data["building_id"]
        )
        update_data["building_id"] = building.id
    if "external_code" in update_data:
        await external_codes.ensure_code_free(
            db, models.Class, organization_id, update_data["external_code"], own_id=db_class.id
        )
    next_start_year = update_data.get("start_year", db_class.start_year)
    next_end_year = update_data.get("end_year", db_class.end_year)

    if next_end_year <= next_start_year:
        raise AppError(
            kind="bad_request",
            code="bad_request",
            detail="The class end year must be greater than its start year.",
        )

    if update_data.get("director_teacher_id") is not None:
        await role_service.resolve_active_teacher_id(
            db, organization_id, update_data["director_teacher_id"]
        )

    home_room_id = update_data.get("home_room_id")
    if home_room_id is not None:
        home_room = await _active_room_of_school(db, home_room_id, organization_id)
        class_size = update_data.get("size", db_class.size)
        if home_room.capacity < class_size:
            raise AppError(
                kind="validation",
                code="home_room_capacity",
                detail=f"Room {home_room.id} has {home_room.capacity} seats for a class of {class_size}.",
                public_context={
                    "room_name": home_room.name,
                    "room_capacity": home_room.capacity,
                    "class_size": class_size,
                },
            )

    before = _class_demand_snapshot(db_class)
    for field, value in update_data.items():
        setattr(db_class, field, value)

    db.add(db_class)
    if not external_codes.only_a_code_changes(update_data):
        await record_scheduler_change(
            db,
            organization_id,
            entity_type="CLASS_DEMAND",
            entity_id=db_class.id,
            operation=models.SchedulerStateChangeOperation.UPDATE,
            before=before,
            after=_class_demand_snapshot(db_class),
            changed_by_membership_id=changed_by_membership_id,
            active_resource=not db_class.is_archived,
        )
    await db.flush()
    await db.refresh(db_class)
    return db_class


async def clear_home_room(
    db: AsyncSession,
    organization_id: int,
    room_id: int,
    changed_by_membership_id: int | None = None,
) -> None:
    """Deixa em Automática as turmas que tinham a sala como sala da turma (D09).

    Corre na mesma transação da remoção da sala e regista cada turma como alteração.
    """
    classes = (
        await db.scalars(
            select(models.Class).where(
                models.Class.organization_id == organization_id,
                models.Class.home_room_id == room_id,
            )
        )
    ).all()
    for db_class in classes:
        before = _class_demand_snapshot(db_class)
        db_class.home_room_id = None
        await record_scheduler_change(
            db,
            organization_id,
            entity_type="CLASS_DEMAND",
            entity_id=db_class.id,
            operation=models.SchedulerStateChangeOperation.UPDATE,
            before=before,
            after=_class_demand_snapshot(db_class),
            changed_by_membership_id=changed_by_membership_id,
            active_resource=not db_class.is_archived,
        )
    await db.flush()


async def delete_class_in_course(
    db: AsyncSession,
    course_id: int,
    class_id: int,
    organization_id: int,
    changed_by_membership_id: int | None = None,
) -> str:
    """Remove uma turma da gestão atual e devolve o efeito aplicado.

    Uma turma publicada ou com operação em curso fica bloqueada. Com histórico
    (horários, sumários, progresso ou fluxos) é arquivada; sem referências é
    eliminada fisicamente. As disciplinas atribuídas e as regras são retiradas
    na mesma transação.
    """
    db_class = await _get_class_by_course_and_org(db, class_id, course_id, organization_id)
    if not db_class:
        raise AppError(
            kind="not_found",
            code="resource_not_found",
            detail=f"Class {class_id} was not found in course {course_id}.",
        )

    if await resource_removal.class_in_use(db, organization_id, class_id):
        raise AppError(
            kind="conflict",
            code="resource_in_use",
            detail=f"Class {class_id} is used by the active schedule.",
        )

    # Same first lock as a student group save, which also writes rows of this class.
    await SchedulerStateService(db).get_active_school_year(organization_id, for_update=True)
    in_a_group = bool(
        await resource_removal.group_names(
            db,
            organization_id,
            models.StudentGroup.classes.any(models.StudentGroupClass.class_id == class_id),
        )
    )
    before = _class_demand_snapshot(db_class)
    effect = (
        "archive"
        if await resource_removal.class_has_history(db, organization_id, class_id)
        else "hard_delete"
    )
    await resource_removal.remove_class_configuration(db, organization_id, class_id)

    if effect == "hard_delete":
        operation = models.SchedulerStateChangeOperation.DELETE
        after = None
        await db.execute(delete(models.Class).where(models.Class.id == class_id))
    else:
        operation = models.SchedulerStateChangeOperation.UPDATE
        db_class.is_archived = True
        after = _class_demand_snapshot(db_class)

    await record_scheduler_change(
        db,
        organization_id,
        entity_type="CLASS_DEMAND",
        entity_id=db_class.id,
        operation=operation,
        before=before,
        after=after,
        changed_by_membership_id=changed_by_membership_id,
        active_resource=in_a_group,
    )
    await db.flush()
    return effect


# ==========================================
#  DASHBOARD DA TURMA (ClassFullDetail)
# ==========================================


def _build_module_data(module, progress_map: dict) -> dict:
    """Constrói dados de um módulo com o seu progresso atual."""
    progress = progress_map.get(module.id)
    completed_minutes, debt_minutes = progress or (0, 0)
    hours_done = completed_minutes / 60
    hours_debt = debt_minutes / 60
    completed = completed_minutes >= module.hours_total * 60
    pct = (
        min(100.0, round((hours_done / module.hours_total) * 100, 1))
        if module.hours_total > 0
        else 0.0
    )

    return {
        "id": module.id,
        "name": module.name,
        "code": module.code,
        "hours_total": float(module.hours_total),
        "order": module.order,
        "teacher_id": module.teacher_id,
        "hours_completed": round(hours_done, 1),
        "hours_debt": round(hours_debt, 1),
        "is_completed": completed,
        "percentage": pct,
    }


def _subject_modules_payload(
    modules,
    own: dict[int, OwnValues],
    link_teacher_id: int | None,
    teachers: dict[int, models.Teacher],
) -> list[dict]:
    """Lista os módulos da disciplina por ordem, com os valores da turma.

    ``hours_total``, ``order`` e o professor são os efetivos; ``own_*`` são os valores
    próprios da turma, ou ``None`` quando o módulo herda.
    """
    payload = []
    for module in sorted(modules, key=lambda m: m.order):
        own_teacher, own_minutes, own_order = own.get(module.id, (None, None, None))
        effective = effective_module(module, link_teacher_id, own.get(module.id))
        payload.append(
            {
                "id": module.id,
                "name": module.name,
                "code": module.code,
                "hours_total": effective.required_minutes / 60,
                "order": effective.order,
                "selected": module.id in own,
                "catalogue_hours_total": float(module.hours_total),
                "catalogue_order": module.order,
                "teacher_id": effective.teacher_id,
                **_teacher_fields(teachers.get(effective.teacher_id)),
                "own_teacher_id": own_teacher,
                "own_required_minutes": own_minutes,
                "own_order": own_order,
            }
        )
    return payload


def _build_subject_with_progress(subject, selected_modules, progress_map: dict) -> dict:
    """Constrói dados de uma disciplina a partir dos módulos selecionados."""
    modules_data = []
    subject_total = 0.0
    subject_completed = 0.0

    for module in sorted(selected_modules, key=lambda m: m.order):
        module_data = _build_module_data(module, progress_map)
        modules_data.append(module_data)
        subject_total += module.hours_total
        progress = progress_map.get(module.id)
        if progress:
            subject_completed += progress[0] / 60

    overall_pct = (
        min(100.0, round((subject_completed / subject_total) * 100, 1))
        if subject_total > 0
        else 0.0
    )

    return {
        "id": subject.id,
        "name": subject.name,
        "room_type": subject.room_type,
        "modules": modules_data,
        "total_hours": round(subject_total, 1),
        "completed_hours": round(subject_completed, 1),
        "overall_percentage": overall_pct,
    }


async def get_class_full_details(db: AsyncSession, class_id: int, organization_id: int):
    """
    Busca turma com curso, disciplinas, módulos e progresso.
    Retorna a árvore completa para o dashboard da turma (ClassDetails.jsx).

    FONTE DE VERDADE: ClassSubjectLink (as disciplinas atribuídas à turma),
    NÃO a lista de disciplinas do curso. Isto permite que cada turma tenha
    disciplinas diferentes, refletindo a gestão feita na página ClassSubjects.

    4 Pilares:
    🔐 Security: Filtra por organization_id — cada organização só vê suas turmas
    ⚡ Optimization: 2 queries com selectinload (vs N+1 de lazy loading)
    ⚙️ Stability: Progresso calculado server-side como fonte de verdade única
    📈 Scalability: Padrão extensível para futuras features (alunos, notas)
    """
    # 1. Buscar turma com curso
    query = (
        select(models.Class)
        .where(models.Class.id == class_id, models.Class.organization_id == organization_id)
        .options(
            selectinload(models.Class.course),
            joinedload(models.Class.home_room).joinedload(models.Room.room_type),
        )
    )
    result = await db.execute(query)
    db_class = result.scalars().first()

    if not db_class:
        return None

    # 2. Construir base da resposta
    response = {
        "id": db_class.id,
        "name": db_class.name,
        "size": db_class.size,
        "grade_level": db_class.grade_level,
        "start_year": db_class.start_year,
        "end_year": db_class.end_year,
        "external_code": db_class.external_code,
        "organization_id": db_class.organization_id,
        "course_id": db_class.course_id,
        "course": db_class.course,
        "building_id": db_class.building_id,
        "director_teacher_id": db_class.director_teacher_id,
        "home_room_id": db_class.home_room_id,
        "home_room": db_class.home_room,
        "subjects": [],
        "before_cronos_until": await opening_hours_service.first_published_day_before(
            db, organization_id
        ),
    }

    # 3. Buscar disciplinas da turma via ClassSubjectLink (fonte de verdade)
    links_query = (
        select(models.ClassSubjectLink)
        .where(
            models.ClassSubjectLink.organization_id == organization_id,
            models.ClassSubjectLink.class_id == class_id,
            models.ClassSubjectLink.grade_level == db_class.grade_level,
        )
        .options(*_LINK_SUBJECT_OPTIONS)
    )
    links_result = await db.execute(links_query)
    links = links_result.scalars().all()

    if not links:
        return response

    # 4. Buscar progresso EXPLICITAMENTE por class_id (isolamento de turma).
    #    A nova contabilização v1 é a fonte de verdade quando existir.
    progress_map = await class_progress_map(db, organization_id, class_id)
    if progress_map is None:
        progress_query = (
            select(
                models.ProgressLedgerEntry.module_id,
                func.coalesce(func.sum(models.ProgressLedgerEntry.completed_minutes_delta), 0),
                func.coalesce(func.sum(models.ProgressLedgerEntry.debt_minutes_delta), 0),
            )
            .where(
                models.ProgressLedgerEntry.organization_id == organization_id,
                models.ProgressLedgerEntry.class_id == class_id,
            )
            .group_by(models.ProgressLedgerEntry.module_id)
        )
        progress_result = await db.execute(progress_query)
        progress_map = {row[0]: (int(row[1]), int(row[2])) for row in progress_result.all()}

    # 5. Construir árvore de disciplinas com progresso dos módulos marcados
    selected_map = await _selected_module_map(db, organization_id, [link.id for link in links])
    subjects = []
    for link in sorted(links, key=lambda item: item.subject.name if item.subject else ""):
        subject = link.subject
        if not subject:
            continue
        selected_modules = selected_class_modules(
            subject, selected_map.get(link.id, {}), link.teacher_id
        )
        subjects.append(_build_subject_with_progress(subject, selected_modules, progress_map))
    teachers = await _teachers_by_id(
        db,
        organization_id,
        {m["teacher_id"] for item in subjects for m in item["modules"] if m["teacher_id"]},
    )
    opening = await opening_hours_service.opening_minutes_by_module(db, organization_id, class_id)
    for item in subjects:
        for module in item["modules"]:
            module.update(_teacher_fields(teachers.get(module["teacher_id"])))
            module["hours_before_cronos"] = round(opening.get(module["id"], 0) / 60, 1)
    response["subjects"] = subjects

    return response


async def update_class_progress(
    db: AsyncSession,
    class_id: int,
    progress_updates: list[schemas.ClassProgressUpdate],
    organization_id: int,
    *,
    membership_id: int | None = None,
    now_utc: datetime | None = None,
):
    """
    Atualiza o progresso de módulos para uma turma (upsert).
    Auto-calcula is_completed quando hours_completed >= hours_total.

    FONTE DE VERDADE: ClassSubjectLink — só permite atualizar módulos
    de disciplinas effectivamente atribuídas à turma.

    4 Pilares:
    🔐 Security: Valida turma pertence à org + módulo pertence às disciplinas da turma
    ⚡ Optimization: Upsert batch via ON CONFLICT (evita N queries individuais)
    ⚙️ Stability: Transação atómica — ou atualiza tudo ou nada
    📈 Scalability: Suporta atualização de múltiplos módulos de uma vez
    """
    # 1. Validar turma existe e pertence à org
    db_class = await _get_class_by_org(db, class_id, organization_id)

    if not db_class:
        raise AppError(
            kind="not_found",
            code="resource_not_found",
            detail=f"Class {class_id} was not found in organization {organization_id}.",
        )

    # 2. Carregar a seleção atual do ano da turma e validar os módulos pedidos
    #    antes de qualquer escrita, no caminho v1 ou no caminho legado.
    links_query = (
        select(models.ClassSubjectLink)
        .where(
            models.ClassSubjectLink.organization_id == organization_id,
            models.ClassSubjectLink.class_id == class_id,
            models.ClassSubjectLink.grade_level == db_class.grade_level,
        )
        .options(*_LINK_SUBJECT_OPTIONS)
    )
    links_result = await db.execute(links_query)
    links = links_result.scalars().all()

    if not links:
        raise AppError(
            kind="bad_request",
            code="bad_request",
            detail=f"Class {class_id} has no assigned subjects.",
        )

    # Construir mapa dos módulos marcados: {module_id: hours_total}
    selected_map = await _selected_module_map(db, organization_id, [link.id for link in links])
    valid_modules = {
        module.id: module.hours_total
        for link in links
        if link.subject is not None
        for module in selected_class_modules(link.subject, selected_map.get(link.id, {}))
    }

    for update in progress_updates:
        if update.module_id not in valid_modules:
            raise AppError(
                kind="bad_request",
                code="bad_request",
                detail=f"Module {update.module_id} is not assigned to class {class_id}.",
            )

    # 3. Quando a nova contabilização existe, os acertos vão para o ledger v1.
    if membership_id is not None:
        handled = await adjust_class_progress(
            db,
            organization_id,
            class_id,
            progress_updates,
            membership_id=membership_id,
            now_utc=now_utc or scheduler_jobs.scheduler_now(),
        )
        if handled:
            return

    # 4. Sem dados v1, mantém o caminho legado (removido na W12).
    # Append adjustments; the ledger is the only stored progress truth.
    for update in progress_updates:
        hours_total = valid_modules[update.module_id]
        target_minutes = int(round(min(update.hours_completed, hours_total) * 60))
        current_minutes = await db.scalar(
            select(
                func.coalesce(func.sum(models.ProgressLedgerEntry.completed_minutes_delta), 0)
            ).where(
                models.ProgressLedgerEntry.organization_id == organization_id,
                models.ProgressLedgerEntry.class_id == class_id,
                models.ProgressLedgerEntry.module_id == update.module_id,
            )
        )
        delta = target_minutes - int(current_minutes or 0)
        if delta:
            db.add(
                models.ProgressLedgerEntry(
                    organization_id=organization_id,
                    source_type="MANUAL_ADJUSTMENT",
                    source_id=class_id,
                    class_id=class_id,
                    module_id=update.module_id,
                    completed_minutes_delta=delta,
                    debt_minutes_delta=0,
                    idempotency_key=f"manual:{organization_id}:{class_id}:{update.module_id}:{uuid.uuid4()}",
                )
            )

    await db.flush()


# ==========================================
#  DISCIPLINAS DA TURMA (Class-Subject Link)
#  Gestão curso-cêntrica de professores
# ==========================================


async def get_class_subjects(db: AsyncSession, class_id: int, organization_id: int):
    """
    Lista disciplinas associadas à turma (para o grade_level atual).
    Inclui professor atribuído (se houver).

    Retorna: ClassSubjectsListRead
    """
    # 1. Buscar turma com curso
    class_query = (
        select(models.Class)
        .where(models.Class.id == class_id, models.Class.organization_id == organization_id)
        .options(selectinload(models.Class.course))
    )

    result = await db.execute(class_query)
    db_class = result.scalars().first()

    if not db_class:
        return None

    # 2. Buscar disciplinas associadas à turma para o grade_level atual
    links_query = (
        select(models.ClassSubjectLink)
        .where(
            models.ClassSubjectLink.organization_id == organization_id,
            models.ClassSubjectLink.class_id == class_id,
            models.ClassSubjectLink.grade_level == db_class.grade_level,
        )
        .options(
            selectinload(models.ClassSubjectLink.subject).joinedload(models.Subject.room_type),
        )
    )

    links_result = await db.execute(links_query)
    links = links_result.scalars().all()

    # 3. Catálogo e valores próprios numa só consulta; professores numa só consulta
    catalogue, own_by_link = await _subject_catalogue_with_selection(db, organization_id, links)
    teacher_ids = {link.teacher_id for link in links if link.teacher_id}
    for own in own_by_link.values():
        teacher_ids |= {values[0] for values in own.values() if values[0]}
    teachers = await _teachers_by_id(db, organization_id, teacher_ids)

    # 3b. Junção de cada ligação, numa única consulta em lote (J02).
    link_ids = [link.id for link in links]
    joint_by_link = await joint_lesson_service.load_joint_groups_by_link(
        db, organization_id, link_ids
    )

    # 4. Construir resposta
    subjects_data = []
    for link in sorted(links, key=lambda item: item.subject.name if item.subject else ""):
        subjects_data.append(
            {
                "id": link.id,
                "subject_id": link.subject_id,
                "subject_name": link.subject.name if link.subject else "",
                "room_type": link.subject.room_type if link.subject else None,
                "grade_level": link.grade_level,
                "teacher_id": link.teacher_id,
                "teacher_name": teachers[link.teacher_id].name if link.teacher_id else None,
                "external_code": link.external_code,
                "subject_external_code": link.subject.external_code if link.subject else None,
                "modules": _subject_modules_payload(
                    catalogue.get(link.subject_id, []),
                    own_by_link.get(link.id, {}),
                    link.teacher_id,
                    teachers,
                ),
                "joint_group": joint_by_link.get(link.id),
            }
        )

    return {
        "class_id": db_class.id,
        "class_name": db_class.name,
        "course_name": db_class.course.name if db_class.course else None,
        "course_abbreviation": db_class.course.abbreviation if db_class.course else None,
        "grade_level": db_class.grade_level,
        "subjects": subjects_data,
    }


async def add_class_subject(
    db: AsyncSession,
    class_id: int,
    subject_id: int,
    organization_id: int,
    changed_by_membership_id: int | None = None,
):
    """
    Adiciona uma disciplina à turma (para o grade_level atual).

    Validações:
    - Turma existe e pertence à org
    - Disciplina existe e pertence à org
    - Disciplina não está já associada à turma neste grade_level
    """
    # 1. Buscar turma
    db_class = await _get_class_by_org(db, class_id, organization_id)

    if not db_class:
        raise AppError(
            kind="not_found",
            code="resource_not_found",
            detail=f"Class {class_id} was not found in organization {organization_id}.",
        )
    if db_class.is_archived:
        raise AppError(
            kind="bad_request",
            code="bad_request",
            detail=f"Class {class_id} is archived and cannot receive new subjects.",
        )

    # 2. Buscar disciplina
    subject_query = select(models.Subject).where(
        models.Subject.id == subject_id, models.Subject.organization_id == organization_id
    )
    subject_result = await db.execute(subject_query)
    db_subject = subject_result.scalars().first()

    if not db_subject:
        raise AppError(
            kind="not_found",
            code="resource_not_found",
            detail=f"Subject {subject_id} was not found in organization {organization_id}.",
        )
    if db_subject.is_archived:
        raise AppError(
            kind="bad_request",
            code="bad_request",
            detail=f"Subject {subject_id} is archived and cannot be assigned.",
        )

    # 3. Verificar se já existe
    existing_query = select(models.ClassSubjectLink).where(
        models.ClassSubjectLink.organization_id == organization_id,
        models.ClassSubjectLink.class_id == class_id,
        models.ClassSubjectLink.subject_id == subject_id,
        models.ClassSubjectLink.grade_level == db_class.grade_level,
    )
    existing_result = await db.execute(existing_query)

    if existing_result.scalars().first():
        raise AppError(
            kind="bad_request",
            code="bad_request",
            detail=f"Subject {subject_id} is already assigned to class {class_id}.",
        )

    # 4. Criar associação
    link = models.ClassSubjectLink(
        organization_id=organization_id,
        class_id=class_id,
        subject_id=subject_id,
        grade_level=db_class.grade_level,
        teacher_id=None,
    )
    db.add(link)

    # 5. Sync currículo: garantir que a disciplina está no course_subject_link
    existing_cs = await db.execute(
        select(models.course_subject_link).where(
            models.course_subject_link.c.organization_id == organization_id,
            models.course_subject_link.c.course_id == db_class.course_id,
            models.course_subject_link.c.subject_id == subject_id,
        )
    )
    if not existing_cs.first():
        await db.execute(
            models.course_subject_link.insert().values(
                organization_id=organization_id, course_id=db_class.course_id, subject_id=subject_id
            )
        )

    await db.flush()
    # D03: a new class subject starts with every module of the subject selected.
    module_ids = (
        await db.scalars(
            select(models.Module.id)
            .where(
                models.Module.organization_id == organization_id,
                models.Module.subject_id == subject_id,
            )
            .order_by(models.Module.order)
        )
    ).all()
    if module_ids:
        await db.execute(
            models.class_subject_module.insert(),
            [
                {
                    "organization_id": organization_id,
                    "class_subject_link_id": link.id,
                    "module_id": module_id,
                }
                for module_id in module_ids
            ],
        )
    await record_scheduler_change(
        db,
        organization_id,
        entity_type="CLASS_SUBJECT_ASSIGNMENT",
        entity_id=link.id,
        operation=models.SchedulerStateChangeOperation.CREATE,
        before=None,
        after=_class_subject_snapshot(link, module_ids),
        changed_by_membership_id=changed_by_membership_id,
        active_resource=not db_class.is_archived,
    )
    await db.flush()
    await db.refresh(link)

    return link


@dataclass(frozen=True)
class _JointModules:
    """The member links of a joint group and the modules the group shares."""

    link_ids: list[int]
    module_ids: set[int]


async def _own_module_values(
    db: AsyncSession, organization_id: int, link_ids: list[int]
) -> dict[int, dict[int, OwnValues]]:
    selection = models.class_subject_module
    rows = await db.execute(
        select(
            selection.c.class_subject_link_id,
            selection.c.module_id,
            selection.c.teacher_id,
            selection.c.required_minutes,
            selection.c.order,
        ).where(
            selection.c.organization_id == organization_id,
            selection.c.class_subject_link_id.in_(link_ids),
        )
    )
    values: dict[int, dict[int, OwnValues]] = defaultdict(dict)
    for link_id, module_id, teacher_id, required_minutes, order in rows.all():
        values[link_id][module_id] = (teacher_id, required_minutes, order)
    return values


async def _require_teacher_for_subject(
    db: AsyncSession, organization_id: int, subject_id: int, teacher_id: int
) -> models.Teacher:
    """The teacher belongs to the school and is qualified in the subject."""
    teacher = (
        (
            await db.execute(
                select(models.Teacher)
                .where(
                    models.Teacher.id == teacher_id,
                    models.Teacher.organization_id == organization_id,
                )
                .options(selectinload(models.Teacher.subjects))
            )
        )
        .scalars()
        .first()
    )
    if not teacher:
        raise AppError(
            kind="not_found",
            code="resource_not_found",
            detail=f"Teacher {teacher_id} was not found in organization {organization_id}.",
        )
    if subject_id not in [subject.id for subject in teacher.subjects]:
        raise AppError(
            kind="bad_request",
            code="teacher_competency_missing",
            detail=f"Teacher {teacher_id} is not qualified for subject {subject_id}.",
        )
    return teacher


async def _require_active_module_owner(
    db: AsyncSession, organization_id: int, subject_id: int, teacher_id: int
) -> None:
    teacher = await _require_teacher_for_subject(db, organization_id, subject_id, teacher_id)
    membership = await db.get(models.OrganizationMembership, teacher.organization_membership_id)
    if (
        membership is None
        or membership.lifecycle_status != models.MembershipLifecycleStatus.active
        or not membership.can_teach
    ):
        raise AppError(
            kind="bad_request",
            code="teacher_inactive",
            detail=f"Teacher {teacher_id} is not an active teacher of the school.",
        )


def _module_edits(update_data: dict) -> dict[int, dict[str, int | None]]:
    """The fields sent for each module; a field that was not sent stays as it is."""
    edits: dict[int, dict[str, int | None]] = {}
    for item in update_data.get("modules") or []:
        if item["module_id"] in edits:
            raise AppError(
                kind="bad_request",
                code="bad_request",
                detail="modules contains duplicate modules.",
            )
        edits[item["module_id"]] = {key: value for key, value in item.items() if key != "module_id"}
    return edits


async def _check_module_owners(
    db: AsyncSession,
    organization_id: int,
    subject_id: int,
    edits: dict[int, dict],
    own: dict[int, OwnValues],
) -> None:
    """A teacher being set must be active and qualified; the one who already owns it is not asked."""
    for module_id, fields in edits.items():
        teacher_id = fields.get("teacher_id")
        if teacher_id is not None and teacher_id != own.get(module_id, (None,))[0]:
            await _require_active_module_owner(db, organization_id, subject_id, teacher_id)


async def _check_hours_not_below_given(
    db: AsyncSession,
    organization_id: int,
    school_year_id: int | None,
    subject_id: int,
    edits: dict[int, dict],
    classes_of_module: dict[int, list[int]],
) -> None:
    """F1-I05: the hours of a module cannot fall below what the class gave, plus what it still owes."""
    wanted = {m: f["required_minutes"] for m, f in edits.items() if "required_minutes" in f}
    if not wanted or school_year_id is None:
        return
    catalogue = dict(
        (
            await db.execute(
                select(models.Module.id, models.Module.required_minutes).where(
                    models.Module.organization_id == organization_id,
                    models.Module.id.in_(list(wanted)),
                )
            )
        ).all()
    )
    for class_id in sorted({c for module_id in wanted for c in classes_of_module[module_id]}):
        given_by_module = await load_given_by_module(
            db, organization_id, school_year_id, class_id, subject_id
        )
        debt_by_module = await load_open_debt_by_module(
            db, organization_id, class_id, subject_id, list(wanted)
        )
        for module_id, minutes in wanted.items():
            if class_id not in classes_of_module[module_id]:
                continue
            required = catalogue[module_id] if minutes is None else minutes
            given = given_by_module.get(module_id, 0)
            debt = debt_by_module[module_id]
            if given > required:
                raise AppError(
                    kind="bad_request",
                    code="module_hours_below_given",
                    detail=(
                        f"O módulo já tem {given} minutos dados na turma e não pode "
                        f"ficar com {required} minutos."
                    ),
                    public_context={
                        "module_id": module_id,
                        "given_minutes": given,
                        "required_minutes": required,
                    },
                )
            if given + debt > required:
                raise AppError(
                    kind="bad_request",
                    code="module_hours_below_debt",
                    detail=(
                        f"O módulo já tem {given} minutos dados e {debt} minutos em dívida "
                        f"na turma e não pode ficar com {required} minutos."
                    ),
                    public_context={
                        "module_id": module_id,
                        "given_minutes": given,
                        "debt_minutes": debt,
                        "required_minutes": required,
                    },
                )


def _order_added_modules(
    current_module_ids: list[int],
    next_module_ids: list[int],
    own: dict[int, OwnValues],
    edits: dict[int, dict],
) -> None:
    """A module ticked in a class with its own order goes last, so the order stays complete (W18)."""
    added = [module_id for module_id in next_module_ids if module_id not in current_module_ids]
    if not added or any("order" in edits.get(module_id, {}) for module_id in added):
        return
    kept = [module_id for module_id in next_module_ids if module_id in current_module_ids]
    kept_orders = [
        edits.get(module_id, {}).get("order", own.get(module_id, (None, None, None))[2])
        for module_id in kept
    ]
    for module_id, order in orders_for_added_modules(kept_orders, added).items():
        edits.setdefault(module_id, {})["order"] = order


def _check_own_orders(
    next_module_ids: list[int], own: dict[int, OwnValues], edits: dict[int, dict]
) -> None:
    """W18: after the change the selected modules have an own order all together or none."""
    orders = []
    for module_id in next_module_ids:
        order = own.get(module_id, (None, None, None))[2]
        if "order" in edits.get(module_id, {}):
            order = edits[module_id]["order"]
        orders.append(order)
    if not own_orders_are_valid(orders):
        raise AppError(
            kind="bad_request",
            code="module_order_invalid",
            detail="A ordem dos módulos da turma tem de ser indicada em todos ou em nenhum, sem repetições.",
        )


async def _joint_modules(
    db: AsyncSession, organization_id: int, group_id: int | None
) -> _JointModules | None:
    if group_id is None:
        return None
    return _JointModules(
        await _joint_member_link_ids(db, organization_id, group_id),
        set(await _joint_module_ids(db, organization_id, group_id)),
    )


async def _check_joint_modules_agree(
    db: AsyncSession,
    organization_id: int,
    joint: _JointModules,
    edits: dict[int, dict],
    new_link_teacher: tuple[bool, int | None],
    link_id: int,
) -> None:
    """W01: a joint module has one teacher, one set of hours and one place in the order.

    An edit of the teacher or hours of a joint module goes to every member, so only a
    member that already holds other values, or a new link teacher that a member
    overrides, can break the rule. The own order belongs to the class that is edited,
    so it can differ from the others and is refused.
    """
    own = await _own_module_values(db, organization_id, joint.link_ids)
    link_teachers = dict(
        (
            await db.execute(
                select(models.ClassSubjectLink.id, models.ClassSubjectLink.teacher_id).where(
                    models.ClassSubjectLink.organization_id == organization_id,
                    models.ClassSubjectLink.id.in_(joint.link_ids),
                )
            )
        ).all()
    )
    catalogue = {
        module.id: module
        for module in (
            await db.scalars(
                select(models.Module).where(
                    models.Module.organization_id == organization_id,
                    models.Module.id.in_(joint.module_ids),
                )
            )
        ).all()
    }
    teacher_changes, new_teacher = new_link_teacher
    orders: dict[int, dict[int, int]] = {member_id: {} for member_id in joint.link_ids}
    for module_id in sorted(joint.module_ids):
        seen = set()
        for member_id in joint.link_ids:
            teacher, minutes, order = own.get(member_id, {}).get(module_id, (None, None, None))
            fields = edits.get(module_id, {})
            teacher = fields["teacher_id"] if "teacher_id" in fields else teacher
            minutes = fields["required_minutes"] if "required_minutes" in fields else minutes
            if member_id == link_id and "order" in fields:
                order = fields["order"]
            orders[member_id][module_id] = catalogue[module_id].order if order is None else order
            if teacher is None:
                teacher = new_teacher if teacher_changes else link_teachers[member_id]
            seen.add(
                (teacher, catalogue[module_id].required_minutes if minutes is None else minutes)
            )
        if len(seen) > 1:
            raise AppError(
                kind="conflict",
                code="joint_module_values_differ",
                detail=(
                    f"O módulo {catalogue[module_id].name} em aula conjunta tem professor ou "
                    "horas diferentes nas turmas da junção."
                ),
                public_context={"module_id": module_id},
            )
    violation = joint_lesson_policy.validate_module_order_agrees(
        sorted(joint.module_ids),
        {module.id: module.name for module in catalogue.values()},
        list(orders.values()),
    )
    if violation is not None:
        raise AppError(kind="conflict", code=violation.code, detail=violation.message)


async def _write_module_edits(
    db: AsyncSession,
    organization_id: int,
    link_id: int,
    edits: dict[int, dict],
    joint: _JointModules | None,
) -> None:
    """Save the values; a joint module takes the teacher and hours in every member class (W01)."""
    selection = models.class_subject_module
    for module_id, fields in edits.items():
        shared = {key: value for key, value in fields.items() if key != "order"}
        own_order = {key: value for key, value in fields.items() if key == "order"}
        joint_module = joint is not None and module_id in joint.module_ids
        for link_ids, values in (
            (joint.link_ids if joint_module else [link_id], shared),
            ([link_id], own_order),
        ):
            if values:
                await db.execute(
                    sql_update(selection)
                    .where(
                        selection.c.organization_id == organization_id,
                        selection.c.class_subject_link_id.in_(link_ids),
                        selection.c.module_id == module_id,
                    )
                    .values(**values)
                )


async def _lock_year_and_settle_past_lessons(
    db: AsyncSession, organization_id: int
) -> models.SchedulerSchoolYear | None:
    """Lock the active year for a curriculum change and credit the lessons already given.

    Lock order of every writer: school year, then the school-year state.
    """
    state_service = SchedulerStateService(db)
    year = await state_service.get_active_school_year(organization_id, for_update=True)
    if year is not None:
        await state_service.get_or_create_state(organization_id, year.id)
        await lock_school_year_state(db, organization_id, year.id)
        await settle_past_lessons(db, organization_id, year, scheduler_jobs.scheduler_now())
    return year


async def update_class_subject(
    db: AsyncSession,
    class_id: int,
    subject_id: int,
    payload: schemas.ClassSubjectUpdate,
    organization_id: int,
    changed_by_membership_id: int | None = None,
):
    """
    Atualiza uma associação disciplina-turma: professor, módulos selecionados e, por módulo,
    professor, horas e ordem próprios da turma.

    Usa exclude_unset para distinguir entre 'não enviado' e 'enviado'.
    Uma lista vazia de module_ids é válida e substitui a seleção (D06).
    Um campo de ``modules`` enviado a null volta a herdar; um campo não enviado fica como está.

    Validações (antes de qualquer alteração):
    - Associação existe
    - Se teacher_id não é None, professor existe e tem competência na disciplina
    - Módulos repetidos ou de outra disciplina devolvem 400
    - Módulo de outra organização devolve 404
    - Professor de módulo ativo e qualificado; horas não abaixo das dadas (F1-I05);
      ordem própria em todos os módulos ou em nenhum (W18); módulo conjunto igual em
      todas as turmas (W01)

    Havendo ano letivo, a turma e a disciplina são projetadas logo, na mesma transação
    (W24), e a alteração conta como mudança de planeamento.
    """
    update_data = payload.model_dump(exclude_unset=True)

    # 1. Buscar turma para obter grade_level
    db_class = await _get_class_by_org(db, class_id, organization_id)

    if not db_class:
        raise AppError(
            kind="not_found",
            code="resource_not_found",
            detail=f"Class {class_id} was not found in organization {organization_id}.",
        )
    if db_class.is_archived:
        raise AppError(
            kind="bad_request",
            code="bad_request",
            detail=f"Class {class_id} is archived and cannot be edited.",
        )

    # 2. Buscar associação
    link_query = select(models.ClassSubjectLink).where(
        models.ClassSubjectLink.organization_id == organization_id,
        models.ClassSubjectLink.class_id == class_id,
        models.ClassSubjectLink.subject_id == subject_id,
        models.ClassSubjectLink.grade_level == db_class.grade_level,
    )
    link_result = await db.execute(link_query)
    link = link_result.scalars().first()

    if not link:
        raise AppError(
            kind="not_found",
            code="resource_not_found",
            detail=f"Subject {subject_id} is not assigned to class {class_id}.",
        )
    if external_codes.only_a_code_changes(update_data):
        link.external_code = update_data["external_code"]
        await db.flush()
        return link

    year = await _lock_year_and_settle_past_lessons(db, organization_id)

    current_module_ids = await _load_link_module_ids(db, organization_id, link.id)
    joint_group_id = await _joint_group_for_link(db, organization_id, link.id)
    joint = await _joint_modules(db, organization_id, joint_group_id)
    own_before = (await _own_module_values(db, organization_id, [link.id]))[link.id]
    before = _class_subject_snapshot(link, current_module_ids, own_before)

    # 3. Se teacher_id foi enviado, validar
    if update_data.get("teacher_id") is not None:
        await _require_teacher_for_subject(
            db, organization_id, subject_id, update_data["teacher_id"]
        )

    # 4. Se module_ids foi enviado, validar a lista antes de substituir
    module_ids = update_data.get("module_ids")
    replace_modules = "module_ids" in update_data and module_ids is not None
    unique_module_ids: list[int] = []
    if replace_modules:
        unique_module_ids = list(dict.fromkeys(module_ids))
        if len(unique_module_ids) != len(module_ids):
            raise AppError(
                kind="bad_request",
                code="bad_request",
                detail="module_ids contains duplicate modules.",
            )
        module_rows = (
            await db.execute(
                select(models.Module.id, models.Module.subject_id).where(
                    models.Module.organization_id == organization_id,
                    models.Module.id.in_(unique_module_ids),
                )
            )
        ).all()
        subject_by_module = dict(module_rows)
        for module_id in unique_module_ids:
            if module_id not in subject_by_module:
                raise AppError(
                    kind="not_found",
                    code="resource_not_found",
                    detail=f"Module {module_id} was not found in organization {organization_id}.",
                )
            if subject_by_module[module_id] != subject_id:
                raise AppError(
                    kind="bad_request",
                    code="bad_request",
                    detail=f"Module {module_id} does not belong to subject {subject_id}.",
                )
    next_module_ids = sorted(unique_module_ids) if replace_modules else current_module_ids

    # 4b. Validar os valores próprios por módulo (professor, horas, ordem).
    edits = _module_edits(update_data)
    for module_id in edits:
        if module_id not in next_module_ids:
            raise AppError(
                kind="bad_request",
                code="bad_request",
                detail=f"Module {module_id} is not selected in class {class_id}.",
            )
    await _check_module_owners(db, organization_id, subject_id, edits, own_before)
    if replace_modules:
        _order_added_modules(current_module_ids, next_module_ids, own_before, edits)
    if edits or replace_modules:
        _check_own_orders(next_module_ids, own_before, edits)
    member_classes: dict[int, int] = {link.id: class_id}
    if joint is not None:
        member_classes = dict(
            (
                await db.execute(
                    select(models.ClassSubjectLink.id, models.ClassSubjectLink.class_id).where(
                        models.ClassSubjectLink.organization_id == organization_id,
                        models.ClassSubjectLink.id.in_(joint.link_ids),
                    )
                )
            ).all()
        )
        await _check_joint_modules_agree(
            db,
            organization_id,
            joint,
            edits,
            ("teacher_id" in update_data, update_data.get("teacher_id")),
            link.id,
        )
    await _check_hours_not_below_given(
        db,
        organization_id,
        year.id if year is not None else None,
        subject_id,
        edits,
        {
            module_id: (
                [member_classes[member] for member in joint.link_ids]
                if joint and module_id in joint.module_ids
                else [class_id]
            )
            for module_id in edits
        },
    )

    # 5. Substituir a seleção de módulos quando enviada.
    #    Numa junção, um módulo da aula conjunta não pode ser retirado (J05).
    if replace_modules:
        if joint is not None and joint.module_ids - set(next_module_ids):
            raise AppError(
                kind="conflict",
                code="JOINT_MODULE_LOCKED",
                detail="Retire primeiro este módulo da aula conjunta.",
            )
        # Annul before the selection changes: the debt check reads the live selection.
        retired_module_ids = sorted(set(current_module_ids) - set(next_module_ids))
        if retired_module_ids:
            await annul_retired_module_debt(
                db,
                organization_id,
                class_id,
                subject_id,
                retired_module_ids,
                membership_id=changed_by_membership_id,
            )
        await _replace_link_modules(db, organization_id, link.id, next_module_ids)
    await _write_module_edits(db, organization_id, link.id, edits, joint)

    # 6. Aplicar alterações ao professor
    if "teacher_id" in update_data:
        link.teacher_id = update_data["teacher_id"]
    if "external_code" in update_data:
        link.external_code = update_data["external_code"]

    # 5b. Numa junção, o professor muda em todas as ligações membro (J06).
    if joint is not None and "teacher_id" in update_data:
        await db.execute(
            sql_update(models.ClassSubjectLink)
            .where(
                models.ClassSubjectLink.organization_id == organization_id,
                models.ClassSubjectLink.id.in_(joint.link_ids),
            )
            .values(teacher_id=link.teacher_id)
            .execution_options(synchronize_session=False)
        )

    # 7-8. A dívida aberta acompanha o módulo e a turma e a disciplina afetadas são projetadas
    #      logo (W05, W24).
    if year is not None:
        await project_with_moved_debt(
            db,
            organization_id,
            year,
            {(affected, subject_id) for affected in member_classes.values()},
            membership_id=changed_by_membership_id,
            release_debt=bool(edits or "teacher_id" in update_data),
        )

    own_after = (await _own_module_values(db, organization_id, [link.id]))[link.id]
    await record_scheduler_change(
        db,
        organization_id,
        entity_type="CLASS_SUBJECT_ASSIGNMENT",
        entity_id=link.id,
        operation=models.SchedulerStateChangeOperation.UPDATE,
        before=before,
        after=_class_subject_snapshot(link, next_module_ids, own_after),
        changed_by_membership_id=changed_by_membership_id,
        active_resource=not db_class.is_archived,
    )
    await db.flush()
    await db.refresh(link)

    return link


async def remove_class_subject(
    db: AsyncSession,
    class_id: int,
    subject_id: int,
    organization_id: int,
    changed_by_membership_id: int | None = None,
):
    """
    Remove uma disciplina da turma (para o grade_level atual).

    As horas dadas ficam no histórico. A dívida aberta é anulada e as horas por dar
    saem logo do plano.
    """
    # 1. Buscar turma
    db_class = await _get_class_by_org(db, class_id, organization_id)

    if not db_class:
        raise AppError(
            kind="not_found",
            code="resource_not_found",
            detail=f"Class {class_id} was not found in organization {organization_id}.",
        )

    # 2. Buscar associação
    link_query = select(models.ClassSubjectLink).where(
        models.ClassSubjectLink.organization_id == organization_id,
        models.ClassSubjectLink.class_id == class_id,
        models.ClassSubjectLink.subject_id == subject_id,
        models.ClassSubjectLink.grade_level == db_class.grade_level,
    )
    link_result = await db.execute(link_query)
    link = link_result.scalars().first()

    if not link:
        raise AppError(
            kind="not_found",
            code="resource_not_found",
            detail=f"Subject {subject_id} is not assigned to class {class_id}.",
        )
    before = _class_subject_snapshot(
        link, await _load_link_module_ids(db, organization_id, link.id)
    )
    if await _joint_group_for_link(db, organization_id, link.id) is not None:
        raise AppError(
            kind="conflict",
            code="resource_in_use",
            detail="A ligação pertence a uma aula conjunta.",
        )
    # 3. Remover
    year = await _lock_year_and_settle_past_lessons(db, organization_id)
    await db.delete(link)
    if year is not None:
        await sync_curricular_projection(
            db,
            organization_id,
            year,
            keys={(class_id, subject_id)},
            membership_id=changed_by_membership_id,
        )

    # 4. Sync currículo: se nenhuma outra turma do curso usa esta disciplina, remover do currículo
    course_id = db_class.course_id
    # Subquery: IDs de turmas do mesmo curso
    course_class_ids = select(models.Class.id).where(
        models.Class.organization_id == organization_id,
        models.Class.course_id == course_id,
    )
    other_links = await db.execute(
        select(models.ClassSubjectLink.id).where(
            models.ClassSubjectLink.organization_id == organization_id,
            models.ClassSubjectLink.subject_id == subject_id,
            models.ClassSubjectLink.class_id.in_(course_class_ids),
            models.ClassSubjectLink.id != link.id,
        )
    )
    if not other_links.scalars().first():
        await db.execute(
            models.course_subject_link.delete().where(
                models.course_subject_link.c.organization_id == organization_id,
                models.course_subject_link.c.course_id == course_id,
                models.course_subject_link.c.subject_id == subject_id,
            )
        )

    await record_scheduler_change(
        db,
        organization_id,
        entity_type="CLASS_SUBJECT_ASSIGNMENT",
        entity_id=link.id,
        operation=models.SchedulerStateChangeOperation.DELETE,
        before=before,
        after=None,
        changed_by_membership_id=changed_by_membership_id,
        active_resource=not db_class.is_archived,
    )
    await db.flush()


async def get_available_subjects_for_class(db: AsyncSession, class_id: int, organization_id: int):
    """
    Lista disciplinas disponíveis para adicionar à turma.
    (Disciplinas da org que ainda não estão associadas à turma neste grade_level)
    """
    # 1. Buscar turma
    db_class = await _get_class_by_org(db, class_id, organization_id)

    if not db_class:
        return []

    # 2. Buscar IDs das disciplinas já associadas
    existing_query = select(models.ClassSubjectLink.subject_id).where(
        models.ClassSubjectLink.organization_id == organization_id,
        models.ClassSubjectLink.class_id == class_id,
        models.ClassSubjectLink.grade_level == db_class.grade_level,
    )
    existing_result = await db.execute(existing_query)
    existing_ids = {row[0] for row in existing_result.all()}

    # 3. Buscar todas as disciplinas da org que não estão associadas
    if existing_ids:
        subjects_query = (
            select(models.Subject)
            .options(selectinload(models.Subject.modules), joinedload(models.Subject.room_type))
            .where(
                models.Subject.organization_id == organization_id,
                models.Subject.is_archived.is_(False),
                models.Subject.id.notin_(existing_ids),
            )
            .order_by(models.Subject.name)
        )
    else:
        subjects_query = (
            select(models.Subject)
            .options(selectinload(models.Subject.modules), joinedload(models.Subject.room_type))
            .where(
                models.Subject.organization_id == organization_id,
                models.Subject.is_archived.is_(False),
            )
            .order_by(models.Subject.name)
        )

    subjects_result = await db.execute(subjects_query)
    return subjects_result.scalars().all()


async def get_eligible_teachers_for_subject(
    db: AsyncSession, subject_id: int, organization_id: int
):
    """
    Lista professores elegíveis para lecionar uma disciplina.
    (Professores que têm competência na disciplina via teacher_subject_link)

    Também indica quantas turmas o professor já tem atribuídas.

    Optimization (P1): Usa SQL JOIN via teacher_subject_link em vez de
    carregar todos os professores e filtrar em Python.
    """
    from sqlalchemy import func

    # 1. Buscar disciplina para validar que pertence à org
    subject_query = select(models.Subject).where(
        models.Subject.id == subject_id, models.Subject.organization_id == organization_id
    )
    subject_result = await db.execute(subject_query)
    db_subject = subject_result.scalars().first()

    if not db_subject:
        return []

    # 2. Buscar professores com competência via JOIN (não carrega todos)
    teachers_query = (
        select(models.Teacher)
        .join(
            models.teacher_subject_link,
            models.Teacher.id == models.teacher_subject_link.c.teacher_id,
        )
        .join(
            models.OrganizationMembership,
            models.OrganizationMembership.id == models.Teacher.organization_membership_id,
        )
        .where(
            models.teacher_subject_link.c.subject_id == subject_id,
            models.teacher_subject_link.c.organization_id == organization_id,
            models.Teacher.organization_id == organization_id,
            models.OrganizationMembership.organization_id == organization_id,
            models.OrganizationMembership.lifecycle_status
            == models.MembershipLifecycleStatus.active,
            models.OrganizationMembership.can_teach.is_(True),
        )
        .order_by(models.Teacher.name)
    )

    teachers_result = await db.execute(teachers_query)
    eligible = teachers_result.scalars().all()

    if not eligible:
        return []

    # 3. Contar quantas turmas cada professor já tem para esta disciplina: o dono de cada
    #    módulo (o próprio, ou o professor da ligação quando o módulo não tem um).
    selection = models.class_subject_module
    owner = func.coalesce(selection.c.teacher_id, models.ClassSubjectLink.teacher_id)
    counts_query = (
        select(owner, func.count(func.distinct(models.ClassSubjectLink.id)).label("count"))
        .select_from(models.ClassSubjectLink)
        .outerjoin(
            selection,
            (selection.c.organization_id == models.ClassSubjectLink.organization_id)
            & (selection.c.class_subject_link_id == models.ClassSubjectLink.id),
        )
        .where(
            models.ClassSubjectLink.organization_id == organization_id,
            models.ClassSubjectLink.subject_id == subject_id,
            owner.isnot(None),
        )
        .group_by(owner)
    )

    counts_result = await db.execute(counts_query)
    counts_map = {row[0]: row[1] for row in counts_result.all()}

    # 4. Construir resposta
    result = []
    for teacher in eligible:
        result.append(
            {
                "id": teacher.id,
                "name": teacher.name,
                "is_assigned_elsewhere": teacher.id in counts_map,
                "current_classes_count": counts_map.get(teacher.id, 0),
            }
        )

    return result
