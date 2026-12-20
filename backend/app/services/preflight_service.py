from datetime import UTC, datetime

import structlog
from sqlalchemy import and_, func, or_
from sqlalchemy import select as sa_select
from sqlalchemy.ext.asyncio import AsyncSession

from app import models, schemas
from app.scheduler.domain.availability_marks import ADDITIONAL_SCORE, LESSONS_SCORE
from app.scheduler.domain.candidate import LunchRule, SchedulingStrategy, TeacherPresenceRule
from app.scheduler.domain.constraint_policy import (
    RoomEligibilityReason,
    SchoolConstraintPolicy,
    assess_room_eligibility,
)
from app.scheduler.domain.teacher_presence import (
    PresenceSlot,
    impossible_presence_teacher_ids,
    teacher_can_have_presence,
)
from app.scheduler.infrastructure.models import SchedulerProposalV1
from app.scheduler.infrastructure.snapshot import SnapshotConfigurationError, load_snapshot
from app.services import grid_version_service
from app.services.availability_matrix_service import blank_slots_by_resource
from app.services.progression_service import get_progression
from app.services.scheduler_fingerprint_service import SchedulerFingerprintService
from app.services.scheduler_state_service import SchedulerStateService

COURSES_ROUTE = "/courses"
ROOMS_ROUTE = "/rooms"

logger = structlog.get_logger(__name__)


CONFIG_ROUTE = "/config"


async def _get_latest_settings_with_dates(
    db: AsyncSession,
    organization_id: int,
) -> tuple[models.OrganizationSettings | None, tuple | None]:
    """Calendar settings plus the lunch values, in one tenant query.

    The lunch window lives on ``organization_grid_settings``. Carrying its three
    columns here keeps the preflight free of a second settings round trip while
    preserving the "no grid row means no configured window" behaviour.
    """
    row = (
        await db.execute(
            sa_select(
                models.OrganizationSettings,
                models.OrganizationGridSettings.lunch_window_start,
                models.OrganizationGridSettings.lunch_window_end,
                models.OrganizationGridSettings.lunch_min_duration_minutes,
            )
            .outerjoin(
                models.OrganizationGridSettings,
                models.OrganizationGridSettings.organization_id
                == models.OrganizationSettings.organization_id,
            )
            .where(
                models.OrganizationSettings.organization_id == organization_id,
                models.OrganizationSettings.school_start_date.isnot(None),
                models.OrganizationSettings.school_hard_end_date.isnot(None),
            )
        )
    ).first()
    if row is None:
        return None, None
    return row[0], (row[1], row[2], row[3])


async def _get_generation_workload_counts(
    db: AsyncSession, organization_id: int
) -> tuple[int, int]:
    class_subject_count = await db.scalar(
        sa_select(func.count(models.ClassSubjectLink.id))
        .join(models.Class, models.ClassSubjectLink.class_id == models.Class.id)
        .where(
            models.Class.organization_id == organization_id,
            models.ClassSubjectLink.organization_id == organization_id,
            models.Class.is_archived == False,  # noqa: E712
            models.ClassSubjectLink.grade_level == models.Class.grade_level,
        )
    )
    count = class_subject_count or 0
    return count, count


def _module_teacher():
    """Teacher of a selected module: its own, or the one of the class subject link."""
    return func.coalesce(
        models.class_subject_module.c.teacher_id, models.ClassSubjectLink.teacher_id
    )


def _link_has_teacher(organization_id: int):
    """True when planning has a teacher: on the link or on a selected module of it."""
    own_teacher = (
        sa_select(models.class_subject_module.c.module_id)
        .where(
            models.class_subject_module.c.organization_id == organization_id,
            models.class_subject_module.c.class_subject_link_id == models.ClassSubjectLink.id,
            models.class_subject_module.c.teacher_id.is_not(None),
        )
        .exists()
    )
    return or_(models.ClassSubjectLink.teacher_id.is_not(None), own_teacher)


def _link_modules(organization_id: int):
    """Join of a link to its selected modules; a link without any keeps one empty row."""
    return and_(
        models.class_subject_module.c.organization_id == organization_id,
        models.class_subject_module.c.class_subject_link_id == models.ClassSubjectLink.id,
    )


async def _collect_generation_teacher_ids(db: AsyncSession, organization_id: int) -> set[int]:
    teacher_id = _module_teacher()
    class_subject_teacher_rows = await db.execute(
        sa_select(teacher_id)
        .select_from(models.ClassSubjectLink)
        .join(models.Class, models.ClassSubjectLink.class_id == models.Class.id)
        .outerjoin(models.class_subject_module, _link_modules(organization_id))
        .join(models.Teacher, models.Teacher.id == teacher_id)
        .join(
            models.OrganizationMembership,
            models.OrganizationMembership.id == models.Teacher.organization_membership_id,
        )
        .where(
            models.Class.organization_id == organization_id,
            models.ClassSubjectLink.organization_id == organization_id,
            models.Class.is_archived == False,  # noqa: E712
            models.ClassSubjectLink.grade_level == models.Class.grade_level,
            models.OrganizationMembership.organization_id == organization_id,
            models.OrganizationMembership.lifecycle_status
            == models.MembershipLifecycleStatus.active,
            models.OrganizationMembership.can_teach.is_(True),
        )
        .distinct()
    )
    return {row[0] for row in class_subject_teacher_rows.all()}


async def _collect_generation_subject_ids(db: AsyncSession, organization_id: int) -> set[int]:
    class_subject_subject_rows = await db.execute(
        sa_select(models.ClassSubjectLink.subject_id)
        .join(models.Class, models.ClassSubjectLink.class_id == models.Class.id)
        .where(
            models.Class.organization_id == organization_id,
            models.ClassSubjectLink.organization_id == organization_id,
            models.Class.is_archived == False,  # noqa: E712
            _link_has_teacher(organization_id),
            models.ClassSubjectLink.grade_level == models.Class.grade_level,
        )
        .distinct()
    )
    return {row[0] for row in class_subject_subject_rows.all()}


async def _validate_teacher_availabilities(
    db: AsyncSession,
    organization_id: int,
    teacher_ids: set[int],
    timeslot_ids: set[int],
    blank: dict[int, frozenset[int]],
) -> str | None:
    if not teacher_ids or not timeslot_ids:
        return None

    missing_availability_ids = {
        teacher_id for teacher_id, slots in blank.items() if slots == timeslot_ids
    }
    if not missing_availability_ids:
        return None

    teacher_name_rows = await db.execute(
        sa_select(models.Teacher.name)
        .where(
            models.Teacher.organization_id == organization_id,
            models.Teacher.id.in_(missing_availability_ids),
        )
        .order_by(models.Teacher.name)
    )
    missing_names = [row[0] for row in teacher_name_rows.all()]
    return (
        "Professores sem nenhum bloco marcado na disponibilidade: "
        f"{', '.join(missing_names)}. "
        "Marque pelo menos um bloco como Aulas ou Adicionais em "
        "Equipa > Editar disponibilidade."
    )


async def _validate_class_availability(
    db: AsyncSession,
    organization_id: int,
    timeslot_ids: set[int],
) -> list[schemas.PreflightIssue]:
    """One blocker per eligible class that submitted a grid with every visible block blank.

    A class that never submitted is available everywhere. The eligibility filter
    mirrors the generation inputs: non-archived class, class-subject link with a
    teacher, and a matching grade level.
    """
    if not timeslot_ids:
        return []
    blank = await blank_slots_by_resource(
        db, organization_id, resource="class", timeslot_ids=timeslot_ids
    )
    fully_blank_class_ids = {
        class_id for class_id, slots in blank.items() if slots == set(timeslot_ids)
    }
    if not fully_blank_class_ids:
        return []
    rows = (
        await db.execute(
            sa_select(
                models.Class.id,
                models.Class.name,
                models.Class.course_id,
            )
            .select_from(models.ClassSubjectLink)
            .join(models.Class, models.Class.id == models.ClassSubjectLink.class_id)
            .where(
                models.Class.organization_id == organization_id,
                models.ClassSubjectLink.organization_id == organization_id,
                models.Class.is_archived.is_(False),
                _link_has_teacher(organization_id),
                models.ClassSubjectLink.grade_level == models.Class.grade_level,
                models.Class.id.in_(fully_blank_class_ids),
            )
            .distinct()
            .order_by(models.Class.name, models.Class.id)
        )
    ).all()
    return [
        schemas.PreflightIssue(
            code="CLASS_WITHOUT_AVAILABILITY",
            severity="BLOCKER",
            message=(
                f"A turma {row.name} não tem nenhum bloco marcado na disponibilidade. "
                "Marque pelo menos um bloco como Aulas ou Adicionais."
            ),
            route=f"/courses/{row.course_id}/classes/{row.id}",
        )
        for row in rows
    ]


def _minutes_of_day(value) -> int:
    return value.hour * 60 + value.minute


def _lunch_rule_from_values(
    values: tuple | None,
) -> tuple[LunchRule | None, schemas.PreflightIssue | None]:
    """Build the lunch rule from the carried grid values.

    Missing or partial values mean a school without a configured window; the
    grid-settings validation owns that case. A stored window that violates its
    own invariants is reported as a blocker, never silently treated as no lunch.
    """
    if values is None or any(value is None for value in values):
        return None, None
    try:
        return LunchRule(values[0], values[1], values[2]), None
    except ValueError:
        return None, schemas.PreflightIssue(
            code="INVALID_LUNCH_RULE",
            severity="BLOCKER",
            message="A configuração de almoço da escola é inválida.",
            route=CONFIG_ROUTE,
        )


async def _validate_teacher_presence(
    db: AsyncSession,
    organization_id: int,
    timeslots: list[models.Timeslot],
    teacher_ids: set[int],
    lunch_rule: LunchRule | None,
    teacher_rows: list,
) -> list[schemas.PreflightIssue]:
    """One blocker per teacher whose minimum cannot fit any visible presence (D08).

    Uses the visible grid and the teacher's blank blocks. A teacher is
    blocked only when no day has a contiguous span that reaches the minimum with
    holes inside the maximum gap, keeping the required lunch free. The message
    names the teacher and the deep-link opens their availability panel. The
    active teacher rows are carried from the earlier count query.
    """
    if not teacher_ids or not timeslots:
        return []
    rows = [
        row
        for row in teacher_rows
        if row.id in teacher_ids and row.minimum_presence_hours is not None
    ]
    if not rows:
        return []
    minimum_teacher_ids = {row.id for row in rows}
    blank = await blank_slots_by_resource(
        db,
        organization_id,
        resource="teacher",
        timeslot_ids={slot.id for slot in timeslots},
        resource_ids=minimum_teacher_ids,
    )
    impossible = {(teacher_id, slot_id) for teacher_id, slots in blank.items() for slot_id in slots}
    ordered_slots = sorted(timeslots, key=lambda slot: (slot.day_of_week, slot.start_time, slot.id))
    issues: list[schemas.PreflightIssue] = []
    for row in rows:
        slots_by_weekday: dict[int, list[PresenceSlot]] = {}
        for slot in ordered_slots:
            slots_by_weekday.setdefault(slot.day_of_week, []).append(
                PresenceSlot(
                    _minutes_of_day(slot.start_time),
                    _minutes_of_day(slot.end_time),
                    (row.id, slot.id) not in impossible,
                )
            )
        rule = TeacherPresenceRule(
            row.id,
            row.lunch_required,
            row.minimum_presence_hours * 60,
            row.maximum_presence_gap_hours * 60,
        )
        if teacher_can_have_presence(rule, slots_by_weekday, lunch_rule=lunch_rule):
            continue
        issues.append(
            schemas.PreflightIssue(
                code="TEACHER_PRESENCE_IMPOSSIBLE",
                severity="BLOCKER",
                message=(
                    f"O professor {row.name} não tem nenhuma presença com "
                    f"{row.minimum_presence_hours} h disponíveis. "
                    "Baixe o mínimo, aumente o furo máximo ou reveja a disponibilidade."
                ),
                route=f"/members?teacher_id={row.id}&panel=availability",
            )
        )
    return issues


def _hours_text(minutes: float) -> str:
    return f"{minutes / 60:.1f}".replace(".", ",")


async def _weekly_availability_minutes(
    db: AsyncSession, organization_id: int, teacher_ids: set[int], timeslots: list[models.Timeslot]
) -> dict[int, float]:
    """Aulas plus Adicionais minutes per week, averaging the two weeks when alternating."""
    minutes_by_slot = {
        slot.id: _minutes_of_day(slot.end_time) - _minutes_of_day(slot.start_time)
        for slot in timeslots
    }
    alternating = set(
        await db.scalars(
            sa_select(models.Teacher.id).where(
                models.Teacher.organization_id == organization_id,
                models.Teacher.id.in_(teacher_ids),
                models.Teacher.availability_alternation_start.is_not(None),
            )
        )
    )
    totals: dict[int, float] = dict.fromkeys(teacher_ids, 0.0)
    rows = await db.execute(
        sa_select(models.Availability.teacher_id, models.Availability.timeslot_id).where(
            models.Availability.organization_id == organization_id,
            models.Availability.teacher_id.in_(teacher_ids),
            models.Availability.timeslot_id.in_(minutes_by_slot),
            models.Availability.score.in_((LESSONS_SCORE, ADDITIONAL_SCORE)),
        )
    )
    for teacher_id, timeslot_id in rows.all():
        totals[teacher_id] += minutes_by_slot[timeslot_id]
    # Rows of both weeks were summed, so an alternating teacher's total is halved.
    return {tid: total / 2 if tid in alternating else total for tid, total in totals.items()}


async def _validate_teacher_availability_warnings(
    db: AsyncSession,
    organization_id: int,
    teacher_ids: set[int],
    timeslots: list[models.Timeslot],
    teacher_rows: list,
    *,
    submitted: set[int],
    pace_applies: bool,
) -> list[schemas.PreflightIssue]:
    """Non-blocking W11 warnings: no proposal, or a proposal below the weekly pace."""
    if not teacher_ids:
        return []
    names = {row.id: row.name for row in teacher_rows}
    issues = [
        schemas.PreflightIssue(
            code="TEACHER_WITHOUT_AVAILABILITY",
            severity="WARNING",
            message=(
                f"O professor {names[teacher_id]} ainda não tem proposta de disponibilidade "
                "e conta como disponível em todos os blocos."
            ),
            route=f"/members?teacher_id={teacher_id}&panel=availability",
        )
        for teacher_id in sorted(teacher_ids - submitted, key=lambda tid: (names.get(tid, ""), tid))
        if teacher_id in names
    ]
    if not submitted or not pace_applies:
        return issues
    paces = {
        item.teacher_id: item.required_weekly_hours
        for item in (await get_progression(db, organization_id)).teachers
    }
    offered = await _weekly_availability_minutes(db, organization_id, submitted, timeslots)
    for teacher_id in sorted(submitted, key=lambda tid: (names.get(tid, ""), tid)):
        pace = paces.get(teacher_id)
        if pace is None or teacher_id not in names or offered[teacher_id] >= pace * 60:
            continue
        issues.append(
            schemas.PreflightIssue(
                code="TEACHER_AVAILABILITY_SHORT",
                severity="WARNING",
                message=(
                    f"O professor {names[teacher_id]} marcou {_hours_text(offered[teacher_id])} h "
                    f"por semana (Aulas e Adicionais) e precisa de {_hours_text(pace * 60)} h "
                    "por semana para cumprir o plano."
                ),
                route=f"/members?teacher_id={teacher_id}&panel=availability",
            )
        )
    return issues


async def _validate_subject_requirements(
    db: AsyncSession,
    organization_id: int,
    subject_ids: set[int],
) -> list[str]:
    if not subject_ids:
        return []

    errors: list[str] = []
    module_rows = await db.execute(
        sa_select(models.Module.subject_id, models.Module.required_minutes).where(
            models.Module.organization_id == organization_id,
            models.Module.subject_id.in_(subject_ids),
        )
    )
    modules_by_subject: dict[int, list[int]] = {}
    for subject_id, hours_total in module_rows.all():
        modules_by_subject.setdefault(subject_id, []).append(hours_total)

    missing_module_subject_ids = {
        subject_id for subject_id in subject_ids if subject_id not in modules_by_subject
    }
    invalid_module_subject_ids = {
        subject_id
        for subject_id, hours_list in modules_by_subject.items()
        if any(hours <= 0 for hours in hours_list)
    }
    impacted_subject_ids = missing_module_subject_ids | invalid_module_subject_ids

    if impacted_subject_ids:
        subject_rows = await db.execute(
            sa_select(models.Subject.id, models.Subject.name).where(
                models.Subject.organization_id == organization_id,
                models.Subject.id.in_(impacted_subject_ids),
            )
        )
        subject_name_map = {row[0]: row[1] for row in subject_rows.all()}

        if missing_module_subject_ids:
            missing_names = sorted(
                subject_name_map.get(sid, f"ID {sid}") for sid in missing_module_subject_ids
            )
            errors.append(
                "Disciplinas sem módulos definidos: "
                f"{', '.join(missing_names)}. "
                "Adicione módulos com horas > 0 em Disciplinas."
            )

        if invalid_module_subject_ids:
            invalid_names = sorted(
                subject_name_map.get(sid, f"ID {sid}") for sid in invalid_module_subject_ids
            )
            errors.append(
                "Disciplinas com módulos inválidos (hours_total <= 0): "
                f"{', '.join(invalid_names)}. "
                "Corrija a carga horária dos módulos."
            )

    return errors


def _room_issue_message(issue: dict[str, object]) -> str:
    class_name = issue["class_name"]
    subject_name = issue["subject_name"]
    room_type_name = issue["required_room_type_name"]
    reason = issue["reason"]
    if reason == RoomEligibilityReason.NO_ROOM_OF_TYPE.value:
        return (
            f"{class_name} / {subject_name}: não existe uma sala do tipo «{room_type_name}». "
            "Adicione uma sala desse tipo em Salas."
        )
    if reason == RoomEligibilityReason.INSUFFICIENT_CAPACITY.value:
        return (
            f"{class_name} / {subject_name} ({issue['required_capacity']} alunos): "
            f"a maior sala do tipo «{room_type_name}» tem "
            f"{issue['max_available_capacity']} lugares. Aumente a lotação em Salas."
        )
    return (
        f"{class_name} / {subject_name} ({issue['required_capacity']} alunos): "
        "as salas permitidas pelas regras não têm lugares suficientes. "
        "Ajuste as regras ou as salas em Salas."
    )


async def _validate_room_requirements(
    db: AsyncSession,
    organization_id: int,
) -> list[schemas.PreflightIssue]:
    """One structured NO_ELIGIBLE_ROOM diagnosis per active class/subject pair."""
    rooms = [
        (room.id, room.room_type_id, room.capacity)
        for room in (
            await db.scalars(
                sa_select(models.Room)
                .where(
                    models.Room.organization_id == organization_id,
                    models.Room.is_archived.is_(False),
                )
                .order_by(models.Room.id)
            )
        ).all()
    ]
    constraint_rows = (
        await db.scalars(
            sa_select(models.Constraint).where(models.Constraint.organization_id == organization_id)
        )
    ).all()
    parsed = SchoolConstraintPolicy.parse(constraint_rows)
    specific_rooms = parsed.policy.specific_rooms if parsed.policy is not None else {}

    rows = (
        await db.execute(
            sa_select(
                models.Class.id.label("class_id"),
                models.Class.name.label("class_name"),
                models.Class.size.label("class_size"),
                models.Class.is_archived.label("is_archived"),
                models.Class.course_id.label("course_id"),
                models.Subject.id.label("subject_id"),
                models.Subject.name.label("subject_name"),
                models.Subject.room_type_id.label("required_room_type_id"),
                models.SchoolRoomType.name.label("required_room_type_name"),
                models.SchoolRoomType.is_normal.label("required_room_type_is_normal"),
                models.Class.home_room_id.label("class_home_room_id"),
                models.joint_lesson_group_member.c.group_id.label("joint_group_id"),
            )
            .select_from(models.ClassSubjectLink)
            .join(models.Class, models.Class.id == models.ClassSubjectLink.class_id)
            .join(models.Subject, models.Subject.id == models.ClassSubjectLink.subject_id)
            .join(models.Subject.room_type)
            .outerjoin(
                models.joint_lesson_group_member,
                and_(
                    models.joint_lesson_group_member.c.class_subject_link_id
                    == models.ClassSubjectLink.id,
                    models.joint_lesson_group_member.c.organization_id == organization_id,
                ),
            )
            .where(
                models.ClassSubjectLink.organization_id == organization_id,
                models.Class.organization_id == organization_id,
                models.Subject.organization_id == organization_id,
                models.Class.is_archived.is_(False),
                _link_has_teacher(organization_id),
                models.ClassSubjectLink.grade_level == models.Class.grade_level,
            )
            .order_by(
                models.Class.name,
                models.Subject.name,
                models.Class.id,
                models.Subject.id,
            )
        )
    ).all()

    issues: list[schemas.PreflightIssue] = []
    for row in rows:
        eligibility = assess_room_eligibility(
            rooms,
            required_room_type=row.required_room_type_id,
            required_capacity=row.class_size,
            allowed_room_ids=specific_rooms.get((row.class_id, row.subject_id)),
            home_room_ids=_home_room_ids([row]),
            subject_is_normal=row.required_room_type_is_normal,
        )
        if eligibility.reason is None:
            continue
        context = {
            "class_id": row.class_id,
            "class_name": row.class_name,
            "subject_id": row.subject_id,
            "subject_name": row.subject_name,
            "required_room_type_name": row.required_room_type_name,
            "required_capacity": row.class_size,
            "max_available_capacity": eligibility.max_available_capacity,
            "reason": eligibility.reason.value,
        }
        issues.append(
            schemas.PreflightIssue(
                code="NO_ELIGIBLE_ROOM",
                severity="BLOCKER",
                message=_room_issue_message(context),
                route=ROOMS_ROUTE,
                context=context,
            )
        )
    issues.extend(_joint_requirements_from_rows(rows, rooms, specific_rooms))
    return issues


def _home_room_ids(members) -> list[int]:
    """Home rooms of the classes in a link or joint unit (D12, D06)."""
    return [
        member.class_home_room_id for member in members if member.class_home_room_id is not None
    ]


def _joint_room_message(subject_name, class_names, room_type_name, required_capacity) -> str:
    classes = ", ".join(class_names)
    return (
        f"A aula conjunta de {subject_name} ({classes}) precisa de uma sala de "
        f"{room_type_name} com pelo menos {required_capacity} lugares."
    )


def _joint_requirements_from_rows(
    rows,
    rooms: list[tuple[int, int | None, int]],
    specific_rooms: dict,
) -> list[schemas.PreflightIssue]:
    """Joint group diagnosis reusing the class/subject rows already loaded."""
    groups: dict[int, list] = {}
    for row in rows:
        if row.joint_group_id is None:
            continue
        groups.setdefault(row.joint_group_id, []).append(row)

    issues: list[schemas.PreflightIssue] = []
    for members in groups.values():
        active = [member for member in members if not member.is_archived]
        first = members[0]
        subject_name = first.subject_name
        if len(active) < 2:
            issues.append(
                schemas.PreflightIssue(
                    code="JOINT_GROUP_INCOMPLETE",
                    severity="BLOCKER",
                    message=(
                        f"A aula conjunta de {subject_name} tem menos de duas turmas ativas. "
                        "Edite ou desfaça a junção."
                    ),
                    route=_joint_group_route(active or members),
                )
            )
            continue
        required_capacity = sum(member.class_size for member in active)
        subject_id = first.subject_id
        restricted = [
            specific_rooms[(member.class_id, subject_id)]
            for member in active
            if (member.class_id, subject_id) in specific_rooms
        ]
        allowed_room_ids = None
        if restricted:
            allowed = set(restricted[0])
            for room_ids in restricted[1:]:
                allowed &= set(room_ids)
            allowed_room_ids = allowed
        eligibility = assess_room_eligibility(
            rooms,
            required_room_type=first.required_room_type_id,
            required_capacity=required_capacity,
            allowed_room_ids=allowed_room_ids,
            home_room_ids=_home_room_ids(active),
            subject_is_normal=first.required_room_type_is_normal,
        )
        if eligibility.reason is None:
            continue
        issues.append(
            schemas.PreflightIssue(
                code="JOINT_ROOM_CAPACITY",
                severity="BLOCKER",
                message=_joint_room_message(
                    subject_name,
                    [member.class_name for member in active],
                    first.required_room_type_name,
                    required_capacity,
                ),
                route=ROOMS_ROUTE,
            )
        )
    return issues


def _joint_group_route(members) -> str:
    if not members:
        return COURSES_ROUTE
    member = members[0]
    return f"/courses/{member.course_id}/classes/{member.class_id}/subjects"


class PreflightService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def evaluate(
        self,
        *,
        organization_id: int,
        school_year_id: int | None = None,
        strategy: models.ScheduleGenerationStrategy = models.ScheduleGenerationStrategy.COMPLETE_GENERATION,
        resolve_fingerprint: bool = True,
    ) -> schemas.PreflightReport:
        issues: list[schemas.PreflightIssue] = []

        if school_year_id is None:
            active_school_year = await SchedulerStateService(self.db).get_active_school_year(
                organization_id
            )
            school_year_id = active_school_year.id if active_school_year is not None else None
        if school_year_id is None:
            issues.append(
                schemas.PreflightIssue(
                    code="ACTIVE_SCHOOL_YEAR_REQUIRED",
                    severity="BLOCKER",
                    message="Defina o ano letivo ativo antes de gerar.",
                    route=CONFIG_ROUTE,
                )
            )

        org_settings, lunch_values = await _get_latest_settings_with_dates(self.db, organization_id)
        if org_settings is None:
            issues.append(
                schemas.PreflightIssue(
                    code="MISSING_CALENDAR",
                    severity="BLOCKER",
                    message="Datas do ano letivo não configuradas.",
                    route=CONFIG_ROUTE,
                )
            )

        # Resolve the visible grid once: it answers both "is there a grid?" and
        # the teacher/class availability checks below.
        today = await grid_version_service.school_today(self.db, organization_id)
        resolved_grid = await grid_version_service.resolve_grid(
            self.db,
            organization_id,
            today,
        )
        timeslot_ids = {slot.id for slot in resolved_grid.blocks}
        if not timeslot_ids:
            issues.append(
                schemas.PreflightIssue(
                    code="MISSING_TIMESLOTS",
                    severity="BLOCKER",
                    message="Nenhum bloco de horário configurado.",
                    route=CONFIG_ROUTE,
                )
            )

        lunch_rule, lunch_issue = _lunch_rule_from_values(lunch_values)
        if lunch_issue is not None:
            issues.append(lunch_issue)

        teacher_rows = (
            await self.db.execute(
                sa_select(
                    models.Teacher.id,
                    models.Teacher.name,
                    models.Teacher.lunch_required,
                    models.Teacher.minimum_presence_hours,
                    models.Teacher.maximum_presence_gap_hours,
                )
                .join(
                    models.OrganizationMembership,
                    models.OrganizationMembership.id == models.Teacher.organization_membership_id,
                )
                .where(
                    models.Teacher.organization_id == organization_id,
                    models.OrganizationMembership.organization_id == organization_id,
                    models.OrganizationMembership.lifecycle_status
                    == models.MembershipLifecycleStatus.active,
                    models.OrganizationMembership.can_teach.is_(True),
                )
                .order_by(models.Teacher.name, models.Teacher.id)
            )
        ).all()
        teacher_count = len(teacher_rows)
        if teacher_count == 0:
            issues.append(
                schemas.PreflightIssue(
                    code="MISSING_TEACHERS",
                    severity="BLOCKER",
                    message="Nenhum professor registado.",
                    route="/members",
                )
            )

        class_count = (
            await self.db.scalar(
                sa_select(func.count(models.Class.id)).where(
                    models.Class.organization_id == organization_id,
                    models.Class.is_archived.is_(False),
                )
            )
            or 0
        )
        if class_count == 0:
            issues.append(
                schemas.PreflightIssue(
                    code="MISSING_CLASSES",
                    severity="BLOCKER",
                    message="Nenhuma turma ativa registada.",
                    route=COURSES_ROUTE,
                )
            )

        room_count = (
            await self.db.scalar(
                sa_select(func.count(models.Room.id)).where(
                    models.Room.organization_id == organization_id
                )
            )
            or 0
        )
        if room_count == 0:
            issues.append(
                schemas.PreflightIssue(
                    code="MISSING_ROOMS",
                    severity="BLOCKER",
                    message="Nenhuma sala configurada.",
                    route=ROOMS_ROUTE,
                )
            )

        class_subject_count, lesson_count = await _get_generation_workload_counts(
            self.db, organization_id
        )
        allocations_ready = (class_subject_count > 0) or (lesson_count > 0)
        if not allocations_ready:
            issues.append(
                schemas.PreflightIssue(
                    code="MISSING_ALLOCATIONS",
                    severity="BLOCKER",
                    message="Nenhuma disciplina atribuída a turmas/professores.",
                    route=COURSES_ROUTE,
                )
            )
        else:
            subject_ids = await _collect_generation_subject_ids(self.db, organization_id)
            subject_errors = await _validate_subject_requirements(
                self.db, organization_id, subject_ids
            )
            for s_err in subject_errors:
                issues.append(
                    schemas.PreflightIssue(
                        code="INVALID_SUBJECT_REQUIREMENTS",
                        severity="BLOCKER",
                        message=s_err,
                        route="/subjects",
                    )
                )

            issues.extend(await _validate_room_requirements(self.db, organization_id))

            # One row per live link and selected module drives both assignment issues:
            # an inactive teacher (or a module without a teacher) is a warning, while
            # an active teacher who does not teach the subject blocks generation.
            module_teacher = _module_teacher()
            teacher_present_active = and_(
                module_teacher.is_not(None),
                models.Teacher.id.is_not(None),
                models.OrganizationMembership.id.is_not(None),
                models.OrganizationMembership.lifecycle_status
                == models.MembershipLifecycleStatus.active,
                models.OrganizationMembership.can_teach.is_(True),
            )
            teacher_inactive = ~teacher_present_active
            teacher_unqualified = and_(
                teacher_present_active,
                ~sa_select(1)
                .select_from(models.teacher_subject_link)
                .where(
                    models.teacher_subject_link.c.organization_id == organization_id,
                    models.teacher_subject_link.c.teacher_id == module_teacher,
                    models.teacher_subject_link.c.subject_id == models.ClassSubjectLink.subject_id,
                )
                .exists(),
            )
            assignment_rows = (
                await self.db.execute(
                    sa_select(
                        models.Class.course_id,
                        models.Class.id.label("class_id"),
                        models.Class.name.label("class_name"),
                        models.Subject.id.label("subject_id"),
                        models.Subject.name.label("subject_name"),
                        models.Teacher.name.label("teacher_name"),
                        models.class_subject_module.c.module_id.label("module_id"),
                        models.class_subject_module.c.teacher_id.label("own_teacher_id"),
                        models.Module.name.label("module_name"),
                        teacher_inactive.label("teacher_inactive"),
                        teacher_unqualified.label("teacher_unqualified"),
                    )
                    .select_from(models.ClassSubjectLink)
                    .join(models.Class, models.Class.id == models.ClassSubjectLink.class_id)
                    .join(models.Subject, models.Subject.id == models.ClassSubjectLink.subject_id)
                    .outerjoin(models.class_subject_module, _link_modules(organization_id))
                    .outerjoin(
                        models.Module,
                        and_(
                            models.Module.organization_id == organization_id,
                            models.Module.id == models.class_subject_module.c.module_id,
                        ),
                    )
                    .outerjoin(
                        models.Teacher,
                        and_(
                            models.Teacher.id == module_teacher,
                            models.Teacher.organization_id == organization_id,
                        ),
                    )
                    .outerjoin(
                        models.OrganizationMembership,
                        and_(
                            models.OrganizationMembership.id
                            == models.Teacher.organization_membership_id,
                            models.OrganizationMembership.organization_id == organization_id,
                        ),
                    )
                    .where(
                        models.ClassSubjectLink.organization_id == organization_id,
                        models.Class.organization_id == organization_id,
                        models.Subject.organization_id == organization_id,
                        models.Class.is_archived.is_(False),
                        models.ClassSubjectLink.grade_level == models.Class.grade_level,
                    )
                    .order_by(models.Class.name, models.Subject.name, models.Module.order)
                )
            ).all()

            reported: set[tuple[int, int, int | None]] = set()
            for row in assignment_rows:
                route = f"/courses/{row.course_id}/classes/{row.class_id}/subjects"
                # A teacher inherited from the link is reported once for the link; a
                # teacher chosen for one module is reported with that module.
                owned_module = row.own_teacher_id is not None
                report_key = (row.class_id, row.subject_id, row.module_id if owned_module else None)
                if row.teacher_inactive and report_key not in reported:
                    reported.add(report_key)
                    where = f"na turma {row.class_name} ({row.subject_name})"
                    if owned_module:
                        where += f", módulo {row.module_name},"
                    if row.teacher_name is None:
                        message = (
                            f"Atribuição inválida: a turma {row.class_name} "
                            f"({row.subject_name}) não tem professor atribuído."
                        )
                    else:
                        message = (
                            f"Atribuição inválida: o professor {row.teacher_name} {where} "
                            "não está ativo ou não pode ensinar."
                        )
                    issues.append(
                        schemas.PreflightIssue(
                            code="INVALID_TEACHER_ASSIGNMENT",
                            severity="WARNING",
                            message=message,
                            route=route,
                        )
                    )
                elif row.teacher_unqualified and report_key not in reported:
                    reported.add(report_key)
                    where = f"na turma {row.class_name} ({row.subject_name})"
                    if owned_module:
                        where += f", módulo {row.module_name},"
                    issues.append(
                        schemas.PreflightIssue(
                            code="INVALID_TEACHER_ASSIGNMENT",
                            severity="BLOCKER",
                            message=(
                                f"Atribuição inválida: o professor {row.teacher_name} {where} "
                                "não tem qualificação na disciplina."
                            ),
                            route=route,
                        )
                    )
                if row.module_id is None:
                    issues.append(
                        schemas.PreflightIssue(
                            code="CLASS_SUBJECT_WITHOUT_MODULES",
                            severity="BLOCKER",
                            message=(
                                f"A turma {row.class_name} tem a disciplina "
                                f"{row.subject_name} sem módulos selecionados. Remova a "
                                "disciplina ou selecione pelo menos um módulo."
                            ),
                            route=route,
                        )
                    )

        pending_conditions = [
            SchedulerProposalV1.organization_id == organization_id,
            SchedulerProposalV1.status == "PENDING",
        ]
        if school_year_id is not None:
            pending_conditions.append(SchedulerProposalV1.school_year_id == school_year_id)
        has_pending = (
            await self.db.scalar(
                sa_select(func.count(SchedulerProposalV1.id)).where(*pending_conditions)
            )
            or 0
        )
        if has_pending > 0:
            issues.append(
                schemas.PreflightIssue(
                    code="PENDING_DRAFT",
                    severity="WARNING",
                    message="Existe um rascunho de horário pendente de aprovação.",
                    route="/schedules",
                )
            )

        teacher_ids = await _collect_generation_teacher_ids(self.db, organization_id)
        teacher_blank = await blank_slots_by_resource(
            self.db,
            organization_id,
            resource="teacher",
            timeslot_ids=timeslot_ids,
            resource_ids=teacher_ids,
        )
        teacher_error = await _validate_teacher_availabilities(
            self.db,
            organization_id,
            teacher_ids,
            timeslot_ids,
            teacher_blank,
        )
        if teacher_error:
            issues.append(
                schemas.PreflightIssue(
                    code="MISSING_TEACHER_AVAILABILITY",
                    severity="BLOCKER",
                    message=teacher_error,
                    route="/members",
                )
            )

        issues.extend(await _validate_class_availability(self.db, organization_id, timeslot_ids))

        presence_issues = await _validate_teacher_presence(
            self.db,
            organization_id,
            resolved_grid.blocks,
            teacher_ids,
            lunch_rule,
            teacher_rows,
        )

        if (
            strategy
            in (
                models.ScheduleGenerationStrategy.ADAPTIVE_REPAIR,
                models.ScheduleGenerationStrategy.GRID_CHANGE,
            )
            and org_settings is not None
            and school_year_id is not None
            and timeslot_ids
        ):
            policy = await SchedulerFingerprintService(self.db).repair_policy_snapshot(
                organization_id,
                school_year_id,
            )
            hard_end_date = org_settings.school_hard_end_date
            if hard_end_date is not None and hard_end_date < policy.editable_start_date:
                issues.append(
                    schemas.PreflightIssue(
                        code="REPAIR_WINDOW_INFEASIBLE",
                        severity="BLOCKER",
                        message=(
                            "Reparacao adaptativa bloqueada: nao existe horizonte fora da janela "
                            f"de estabilidade (até {policy.editable_start_date.isoformat()}) antes "
                            f"do hard end date ({hard_end_date.isoformat()})."
                        ),
                        route="/schedules",
                    )
                )

        if (
            strategy is models.ScheduleGenerationStrategy.ADAPTIVE_REPAIR
            and presence_issues
            and not any(issue.severity == "BLOCKER" for issue in issues)
        ):
            try:
                bundle = await load_snapshot(
                    self.db,
                    organization_id,
                    school_year_id=school_year_id,
                    strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
                    now_utc=datetime.now(UTC),
                )
            except SnapshotConfigurationError as exc:
                issues.append(
                    schemas.PreflightIssue(
                        code=exc.code,
                        severity="BLOCKER",
                        message=str(exc),
                        route=CONFIG_ROUTE,
                    )
                )
            else:
                impossible_ids = set(
                    impossible_presence_teacher_ids(bundle.snapshot, bundle.periods)
                )
                presence_issues = await _validate_teacher_presence(
                    self.db,
                    organization_id,
                    resolved_grid.blocks,
                    teacher_ids & impossible_ids,
                    lunch_rule,
                    teacher_rows,
                )
        issues.extend(presence_issues)
        issues.extend(
            await _validate_teacher_availability_warnings(
                self.db,
                organization_id,
                teacher_ids,
                resolved_grid.blocks,
                teacher_rows,
                submitted=set(teacher_blank),
                pace_applies=(
                    org_settings is not None
                    and org_settings.school_hard_end_date is not None
                    and today <= org_settings.school_hard_end_date
                ),
            )
        )

        has_blocker = any(i.severity == "BLOCKER" for i in issues)
        has_warning = any(i.severity == "WARNING" for i in issues)
        if has_blocker:
            status = "BLOCKED"
        elif has_warning:
            status = "READY_WITH_WARNINGS"
        else:
            status = "READY"

        fingerprint = None
        if school_year_id is not None and resolve_fingerprint:
            fp_result = await SchedulerFingerprintService(self.db).generation_input_fingerprint(
                organization_id=organization_id,
                school_year_id=school_year_id,
                strategy=strategy,
            )
            fingerprint = fp_result.value

        return schemas.PreflightReport(
            status=status,
            fingerprint=fingerprint,
            issues=issues,
        )
