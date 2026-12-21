"""Six-level readiness evaluation for schedule generation."""

from __future__ import annotations

import structlog
from sqlalchemy import Date, Integer, and_, cast, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app import models, schemas
from app.models import ScheduleGenerationStrategy
from app.services.scheduler_fingerprint_service import SchedulerFingerprintService

COURSES_ROUTE = "/courses"
ROOMS_ROUTE = "/rooms"

logger = structlog.get_logger(__name__)

STEPS_METADATA = [
    ("ACTIVE_CLASSES", COURSES_ROUTE),
    ("MODULES", "/subjects"),
    ("TEACHERS", "/members"),
    ("TEACHER_ASSIGNMENT", COURSES_ROUTE),
    ("COMPATIBLE_ROOM", ROOMS_ROUTE),
    ("TEACHER_AVAILABILITY", "/members"),
]

READINESS_ISSUE_MESSAGES = {
    "ACTIVE_CLASSES": "Registe pelo menos uma turma ativa.",
    "MODULES": "Adicione módulos com carga horária positiva às disciplinas.",
    "TEACHERS": "Registe pelo menos um professor ativo.",
    "TEACHER_ASSIGNMENT": "Atribua um professor ativo e competente à disciplina da turma.",
    "COMPATIBLE_ROOM": "Registe uma sala compatível com a tipologia e lotação.",
    "TEACHER_AVAILABILITY": (
        "Marque pelo menos um bloco como Aulas ou Adicionais "
        "na disponibilidade dos professores atribuídos."
    ),
}


def modules_all_owned(link, organization_id: int):
    """A link without a teacher is planned when it selects modules and each has its own teacher."""
    selection = models.class_subject_module
    of_link = and_(
        selection.c.organization_id == organization_id,
        selection.c.class_subject_link_id == link.id,
    )
    return exists(select(1).select_from(selection).where(of_link)) & ~exists(
        select(1).select_from(selection).where(of_link, selection.c.teacher_id.is_(None))
    )


class SchoolReadinessService:
    """Evaluate the cumulative readiness chain with one aggregate query."""

    def __init__(self, db: AsyncSession):
        self._db = db

    async def evaluate_bases(
        self,
        organization_id: int,
        *,
        resolve_fingerprint: bool = True,
    ) -> schemas.BasesReadinessResponse:
        class_alias = aliased(models.Class)
        link_alias = aliased(models.ClassSubjectLink)
        subject_alias = aliased(models.Subject)
        teacher_alias = aliased(models.Teacher)
        membership_alias = aliased(models.OrganizationMembership)

        valid_link = (
            (link_alias.organization_id == organization_id)
            & (class_alias.organization_id == organization_id)
            & (subject_alias.organization_id == organization_id)
            & class_alias.is_archived.is_(False)
            & subject_alias.is_archived.is_(False)
            & (link_alias.grade_level == class_alias.grade_level)
            & exists(
                select(1)
                .select_from(models.class_subject_module)
                .join(
                    models.Module,
                    and_(
                        models.Module.organization_id
                        == models.class_subject_module.c.organization_id,
                        models.Module.id == models.class_subject_module.c.module_id,
                    ),
                )
                .where(
                    models.class_subject_module.c.organization_id == organization_id,
                    models.class_subject_module.c.class_subject_link_id == link_alias.id,
                    models.Module.required_minutes > 0,
                )
            )
        )
        competent_teacher = exists(
            select(1)
            .select_from(teacher_alias)
            .join(
                membership_alias,
                membership_alias.id == teacher_alias.organization_membership_id,
            )
            .where(
                teacher_alias.organization_id == organization_id,
                teacher_alias.id == link_alias.teacher_id,
                membership_alias.organization_id == organization_id,
                membership_alias.lifecycle_status == models.MembershipLifecycleStatus.active,
                membership_alias.can_teach.is_(True),
            )
        )
        # A teacher chosen for one module of the link must be competent too.
        owner_teacher = aliased(models.Teacher)
        owner_membership = aliased(models.OrganizationMembership)
        owner_competent = exists(
            select(1)
            .select_from(owner_teacher)
            .join(
                owner_membership,
                owner_membership.id == owner_teacher.organization_membership_id,
            )
            .where(
                owner_teacher.organization_id == organization_id,
                owner_teacher.id == models.class_subject_module.c.teacher_id,
                owner_membership.organization_id == organization_id,
                owner_membership.lifecycle_status == models.MembershipLifecycleStatus.active,
                owner_membership.can_teach.is_(True),
                exists(
                    select(1).where(
                        models.teacher_subject_link.c.organization_id == organization_id,
                        models.teacher_subject_link.c.teacher_id
                        == models.class_subject_module.c.teacher_id,
                        models.teacher_subject_link.c.subject_id == link_alias.subject_id,
                    )
                ),
            )
        )
        unfit_module_owner = exists(
            select(1)
            .select_from(models.class_subject_module)
            .where(
                models.class_subject_module.c.organization_id == organization_id,
                models.class_subject_module.c.class_subject_link_id == link_alias.id,
                models.class_subject_module.c.teacher_id.is_not(None),
                ~owner_competent,
            )
        )
        link_teacher_competent = (
            link_alias.teacher_id.is_not(None)
            & competent_teacher
            & exists(
                select(1).where(
                    models.teacher_subject_link.c.organization_id == organization_id,
                    models.teacher_subject_link.c.teacher_id == link_alias.teacher_id,
                    models.teacher_subject_link.c.subject_id == link_alias.subject_id,
                )
            )
        )
        competent_link = (
            valid_link
            & (
                link_teacher_competent
                | (link_alias.teacher_id.is_(None) & modules_all_owned(link_alias, organization_id))
            )
            & ~unfit_module_owner
        )
        active_teacher = exists(
            select(1)
            .select_from(teacher_alias)
            .join(
                membership_alias,
                membership_alias.id == teacher_alias.organization_membership_id,
            )
            .where(
                teacher_alias.organization_id == organization_id,
                membership_alias.organization_id == organization_id,
                membership_alias.lifecycle_status == models.MembershipLifecycleStatus.active,
                membership_alias.can_teach.is_(True),
            )
        )

        # A joint group is valid only when every member link is valid. The check
        # is folded into the aggregate query so the dashboard budget is unchanged.
        joint_link = aliased(models.ClassSubjectLink)
        joint_class = aliased(models.Class)
        joint_subject = aliased(models.Subject)
        joint_teacher = aliased(models.Teacher)
        joint_membership = aliased(models.OrganizationMembership)
        joint_member = aliased(models.joint_lesson_group_member)
        joint_valid_member = (
            (joint_link.organization_id == organization_id)
            & (joint_class.organization_id == organization_id)
            & (joint_subject.organization_id == organization_id)
            & joint_class.is_archived.is_(False)
            & joint_subject.is_archived.is_(False)
            & (joint_link.grade_level == joint_class.grade_level)
            & (
                (
                    joint_link.teacher_id.is_not(None)
                    & exists(
                        select(1)
                        .select_from(joint_teacher)
                        .join(
                            joint_membership,
                            joint_membership.id == joint_teacher.organization_membership_id,
                        )
                        .where(
                            joint_teacher.organization_id == organization_id,
                            joint_teacher.id == joint_link.teacher_id,
                            joint_membership.organization_id == organization_id,
                            joint_membership.lifecycle_status
                            == models.MembershipLifecycleStatus.active,
                            joint_membership.can_teach.is_(True),
                        )
                    )
                )
                | (joint_link.teacher_id.is_(None) & modules_all_owned(joint_link, organization_id))
            )
            & exists(
                select(1)
                .select_from(models.class_subject_module)
                .join(
                    models.Module,
                    models.Module.id == models.class_subject_module.c.module_id,
                )
                .where(
                    models.class_subject_module.c.organization_id == organization_id,
                    models.class_subject_module.c.class_subject_link_id == joint_link.id,
                    models.Module.organization_id == organization_id,
                    models.Module.subject_id == joint_link.subject_id,
                    models.Module.required_minutes > 0,
                )
            )
        )
        joint_invalid = exists(
            select(1)
            .select_from(joint_member)
            .join(
                models.JointLessonGroup,
                models.JointLessonGroup.id == joint_member.c.group_id,
            )
            .join(joint_link, joint_link.id == joint_member.c.class_subject_link_id)
            .join(joint_class, joint_class.id == joint_link.class_id)
            .join(joint_subject, joint_subject.id == joint_link.subject_id)
            .where(
                joint_member.c.organization_id == organization_id,
                models.JointLessonGroup.organization_id == organization_id,
                ~joint_valid_member,
            )
        )
        # Same rule as assess_room_eligibility: a room of the subject's type, or,
        # for a Normal subject, the class's home room (D12), seating the class.
        type_room = exists(
            select(1)
            .select_from(models.Room)
            .where(
                models.Room.organization_id == organization_id,
                models.Room.room_type_id == subject_alias.room_type_id,
                models.Room.capacity >= class_alias.size,
                models.Room.is_archived.is_(False),
            )
            .correlate(class_alias, subject_alias)
        )
        home_room = exists(
            select(1)
            .select_from(models.Room)
            .where(
                models.Room.organization_id == organization_id,
                models.Room.id == class_alias.home_room_id,
                models.Room.capacity >= class_alias.size,
                models.Room.is_archived.is_(False),
            )
            .correlate(class_alias)
        )
        normal_subject = exists(
            select(1)
            .select_from(models.SchoolRoomType)
            .where(
                models.SchoolRoomType.id == subject_alias.room_type_id,
                models.SchoolRoomType.organization_id == organization_id,
                models.SchoolRoomType.is_normal.is_(True),
            )
            .correlate(subject_alias)
        )
        compatible_room = or_(type_room, and_(normal_subject, home_room))
        compatible_link = competent_link & compatible_room
        free_teacher = exists(
            select(1).where(
                models.Teacher.organization_id == organization_id,
                models.Teacher.id == link_alias.teacher_id,
                models.Teacher.availability_submitted.is_(False),
            )
        ).correlate(link_alias)
        marked_in_timeslot = exists(
            select(1).where(
                models.Availability.organization_id == organization_id,
                models.Availability.teacher_id == link_alias.teacher_id,
                models.Availability.timeslot_id == models.Timeslot.id,
            )
        ).correlate(link_alias, models.Timeslot)
        school_timezone = (
            select(models.SchedulerSchoolYear.timezone)
            .where(
                models.SchedulerSchoolYear.organization_id == organization_id,
                models.SchedulerSchoolYear.is_active.is_(True),
            )
            .limit(1)
            .scalar_subquery()
        )
        school_today = cast(
            func.timezone(func.coalesce(school_timezone, "UTC"), func.now()),
            Date,
        )
        school_weekday = cast(func.extract("isodow", school_today) - 1, Integer)
        first_building_id = (
            select(models.SchoolBuilding.id)
            .where(models.SchoolBuilding.organization_id == organization_id)
            .order_by(models.SchoolBuilding.sort_order, models.SchoolBuilding.id)
            .limit(1)
            .scalar_subquery()
        )
        class_day_override = (
            select(models.ClassBuildingDay.building_id)
            .join(
                models.SchoolBuilding,
                and_(
                    models.SchoolBuilding.organization_id
                    == models.ClassBuildingDay.organization_id,
                    models.SchoolBuilding.id == models.ClassBuildingDay.building_id,
                ),
            )
            .where(
                models.ClassBuildingDay.organization_id == organization_id,
                models.ClassBuildingDay.class_id == class_alias.id,
                models.ClassBuildingDay.weekday == school_weekday,
                or_(
                    models.ClassBuildingDay.valid_from.is_(None),
                    models.ClassBuildingDay.valid_from <= school_today,
                ),
                or_(
                    models.ClassBuildingDay.valid_until.is_(None),
                    models.ClassBuildingDay.valid_until >= school_today,
                ),
                models.SchoolBuilding.has_own_grid.is_(True),
            )
            .order_by(models.ClassBuildingDay.id)
            .limit(1)
            .scalar_subquery()
        )
        effective_building_id = func.coalesce(class_day_override, class_alias.building_id)
        eligible_version_id = (
            select(models.GridVersion.id)
            .where(
                models.GridVersion.organization_id == organization_id,
                models.GridVersion.building_id == effective_building_id,
                models.GridVersion.state == models.GridVersionState.ACTIVE,
                models.GridVersion.effective_date <= school_today,
            )
            .order_by(models.GridVersion.effective_date.desc(), models.GridVersion.id.desc())
            .limit(1)
            .scalar_subquery()
        )
        earliest_version_id = (
            select(models.GridVersion.id)
            .where(
                models.GridVersion.organization_id == organization_id,
                models.GridVersion.building_id == effective_building_id,
                models.GridVersion.state == models.GridVersionState.ACTIVE,
            )
            .order_by(models.GridVersion.effective_date.asc(), models.GridVersion.id.asc())
            .limit(1)
            .scalar_subquery()
        )
        effective_version_id = func.coalesce(eligible_version_id, earliest_version_id)
        block_alias = aliased(models.Timeslot)
        effective_version_has_blocks = exists(
            select(1).where(
                block_alias.organization_id == organization_id,
                block_alias.grid_version_id == effective_version_id,
            )
        )
        timeslot_in_class_grid = or_(
            and_(
                effective_version_id.is_not(None),
                models.Timeslot.grid_version_id == effective_version_id,
            ),
            and_(
                models.Timeslot.grid_version_id.is_(None),
                effective_building_id == first_building_id,
                or_(effective_version_id.is_(None), ~effective_version_has_blocks),
            ),
        )
        possible_timeslot = exists(
            select(1)
            .select_from(models.Timeslot)
            .where(
                models.Timeslot.organization_id == organization_id,
                timeslot_in_class_grid,
                or_(free_teacher, marked_in_timeslot),
            )
            .correlate(link_alias, class_alias)
        )

        active_school_year_id = (
            select(models.SchedulerSchoolYear.id)
            .where(
                models.SchedulerSchoolYear.organization_id == organization_id,
                models.SchedulerSchoolYear.is_active.is_(True),
            )
            .limit(1)
            .scalar_subquery()
        )
        facts_query = select(
            exists(
                select(1).where(
                    models.Class.organization_id == organization_id,
                    models.Class.is_archived.is_(False),
                )
            ).label("active_classes"),
            exists(
                select(1)
                .select_from(models.Module)
                .join(models.Subject, models.Subject.id == models.Module.subject_id)
                .where(
                    models.Module.organization_id == organization_id,
                    models.Module.required_minutes > 0,
                    models.Subject.is_archived.is_(False),
                )
            ).label("modules"),
            active_teacher.label("active_teacher"),
            exists(
                select(1)
                .select_from(link_alias)
                .join(class_alias, class_alias.id == link_alias.class_id)
                .join(subject_alias, subject_alias.id == link_alias.subject_id)
                .where(competent_link)
            ).label("teacher_assignment"),
            exists(
                select(1)
                .select_from(link_alias)
                .join(class_alias, class_alias.id == link_alias.class_id)
                .join(subject_alias, subject_alias.id == link_alias.subject_id)
                .where(compatible_link)
            ).label("compatible_room"),
            exists(
                select(1)
                .select_from(link_alias)
                .join(class_alias, class_alias.id == link_alias.class_id)
                .join(subject_alias, subject_alias.id == link_alias.subject_id)
                .where(compatible_link & possible_timeslot)
            ).label("teacher_availability"),
            joint_invalid.label("joint_invalid"),
            active_school_year_id.label("active_school_year_id"),
        )
        facts = (await self._db.execute(facts_query)).one()._mapping

        depth = 0
        for fact_name in (
            "active_classes",
            "modules",
            "active_teacher",
            "teacher_assignment",
            "compatible_room",
            "teacher_availability",
        ):
            if not facts[fact_name]:
                break
            depth += 1

        joint_issues: list[schemas.PreflightIssue] = []
        if depth == len(STEPS_METADATA) and facts["joint_invalid"]:
            joint_issues.append(
                schemas.PreflightIssue(
                    code="JOINT_GROUP_INCOMPLETE",
                    severity="BLOCKER",
                    message=(
                        "Uma aula conjunta tem ligações inválidas. Corrija as "
                        "disciplinas das turmas ou desfaça a junção."
                    ),
                    route=COURSES_ROUTE,
                )
            )

        step_routes: dict[str, str] = {}
        if depth in (3, 4):
            step_routes["TEACHER_ASSIGNMENT"] = await self._first_class_subject_route(
                organization_id
            )

        fingerprint = None
        if depth == len(STEPS_METADATA):
            active_school_year_id = facts["active_school_year_id"]
            if active_school_year_id is None:
                return self._build_response(
                    depth,
                    [
                        schemas.PreflightIssue(
                            code="ACTIVE_SCHOOL_YEAR_REQUIRED",
                            severity="BLOCKER",
                            message="Defina o ano letivo ativo antes de gerar.",
                            route="/config",
                        )
                    ]
                    + joint_issues,
                    step_routes=step_routes,
                )
            if resolve_fingerprint:
                fingerprint = (
                    await SchedulerFingerprintService(self._db).generation_input_fingerprint(
                        organization_id=organization_id,
                        school_year_id=active_school_year_id,
                        strategy=ScheduleGenerationStrategy.COMPLETE_GENERATION,
                    )
                ).value

        return self._build_response(
            depth,
            joint_issues,
            fingerprint=fingerprint,
            step_routes=step_routes,
        )

    async def _first_class_subject_route(self, organization_id: int) -> str:
        class_alias = aliased(models.Class)
        link_alias = aliased(models.ClassSubjectLink)
        row = (
            await self._db.execute(
                select(class_alias.course_id, class_alias.id)
                .select_from(link_alias)
                .join(class_alias, class_alias.id == link_alias.class_id)
                .where(
                    link_alias.organization_id == organization_id,
                    class_alias.organization_id == organization_id,
                    class_alias.is_archived.is_(False),
                    link_alias.grade_level == class_alias.grade_level,
                )
                .order_by(link_alias.class_id, link_alias.subject_id)
                .limit(1)
            )
        ).first()
        if row is None:
            return COURSES_ROUTE
        return f"/courses/{row.course_id}/classes/{row.id}/subjects"

    def _build_response(
        self,
        depth: int,
        issues: list[schemas.PreflightIssue],
        fingerprint: str | None = None,
        step_routes: dict[str, str] | None = None,
    ) -> schemas.BasesReadinessResponse:
        routes = dict(STEPS_METADATA)
        routes.update(step_routes or {})
        if depth < len(STEPS_METADATA) and not issues:
            code, _ = STEPS_METADATA[depth]
            issues = [
                schemas.PreflightIssue(
                    code=f"{code}_REQUIRED",
                    severity="BLOCKER",
                    message=READINESS_ISSUE_MESSAGES[code],
                    route=routes[code],
                )
            ]
        percentage = round(depth / len(STEPS_METADATA) * 100)
        steps = [
            schemas.ReadinessStep(
                code=code,
                status="COMPLETE" if depth > index else "PENDING",
                route=routes[code],
            )
            for index, (code, _) in enumerate(STEPS_METADATA)
        ]
        return schemas.BasesReadinessResponse(
            percentage=percentage,
            depth=depth,
            complete=depth == len(STEPS_METADATA)
            and not any(issue.severity == "BLOCKER" for issue in issues),
            fingerprint=fingerprint,
            issues=issues,
            steps=steps,
        )
