"""Serviço de Dashboard V1 — agrega métricas chave para o painel do diretor."""

from datetime import UTC, date, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from sqlalchemy import String, and_, case, cast, func, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app import models, schemas
from app.scheduler.domain.dashboard_insights import (
    DebtEvent,
    LessonFact,
    planned_minutes_to_date,
    teacher_totals,
    week_start,
    weekly_debt,
    weekly_pulse,
)
from app.scheduler.infrastructure import occurrences as occurrences_v1
from app.scheduler.infrastructure import operations
from app.scheduler.infrastructure.models import (
    LESSON_TEACHER_ID,
    CurricularAssignment,
    CurricularDebt,
    CurricularDebtRevision,
    CurricularDebtSettlement,
    CurricularExecution,
    CurricularExecutionCredit,
    SchedulerLessonLogV1,
    SchedulerLessonV1,
    SchedulerProposalV1,
    SchedulerVersionV1,
)
from app.services.preflight_service import PreflightService
from app.services.school_readiness_service import SchoolReadinessService


async def get_dashboard_summary(
    db: AsyncSession,
    organization_id: int,
) -> schemas.DashboardResponse:
    """Resolve o modo do dashboard e agrega os dados da organização autenticada."""
    organization = await db.get(models.Organization, organization_id)
    if organization is None:
        raise RuntimeError(f"Organization {organization_id} not found")

    bases = None
    prevalidation = None
    debt_summary = None
    if organization.first_real_schedule_approved_at is None:
        bases = await SchoolReadinessService(db).evaluate_bases(
            organization_id,
            resolve_fingerprint=False,
        )
        prevalidation = await PreflightService(db).evaluate(
            organization_id=organization_id,
            resolve_fingerprint=False,
        )
    else:
        debt_list = await occurrences_v1.get_debts(db, organization_id)
        debt_summary = schemas.DebtSummary(
            **{key: value for key, value in debt_list.items() if key != "items"},
            affected_classes_count=len({item["class_id"] for item in debt_list["items"]}),
        )

    def _run(sync_db):
        snapshot = (
            organization.name,
            organization.foundation_status,
            organization.foundation_completed_at,
            organization.first_real_schedule_approved_at,
        )
        return get_dashboard_summary_sync(
            sync_db,
            organization_id,
            bases=bases,
            prevalidation=prevalidation,
            organization_snapshot=snapshot,
            debt_summary=debt_summary,
        )

    return await db.run_sync(_run)


def get_dashboard_summary_sync(
    db: Session,
    organization_id: int,
    *,
    bases: schemas.BasesReadinessResponse | None = None,
    prevalidation: schemas.PreflightReport | None = None,
    debt_summary: schemas.DebtSummary | None = None,
    organization_snapshot: tuple[
        str,
        models.OrganizationFoundationStatus,
        datetime | None,
        datetime | None,
    ]
    | None = None,
) -> schemas.DashboardResponse:
    """Retorna estatísticas agregadas para o dashboard principal (PREPARATION vs OPERATIONAL discriminada)."""
    today = date.today()

    if organization_snapshot is None:
        org = db.scalar(
            select(models.Organization).where(models.Organization.id == organization_id)
        )
        organization_snapshot = (
            org.name if org else "Escola",
            org.foundation_status if org else models.OrganizationFoundationStatus.NOT_STARTED,
            org.foundation_completed_at if org else None,
            org.first_real_schedule_approved_at if org else None,
        )
    org_name, foundation_status, foundation_completed_at, first_real_approved_at = (
        organization_snapshot
    )

    if first_real_approved_at is None:
        if bases is None:
            raise ValueError("Preparation dashboard requires canonical readiness bases")
        if prevalidation is None:
            raise ValueError("Preparation dashboard requires canonical prevalidation")
        return schemas.PreparationDashboardResponse(
            mode="PREPARATION",
            organization_name=org_name,
            foundation_status=foundation_status,
            foundation_completed_at=foundation_completed_at,
            bases=bases,
            prevalidation=prevalidation,
        )

    # Modo Operacional
    alerts, resources, _, _ = _get_overview(db, organization_id, today)
    schedule_health = _get_v1_schedule_health(db, organization_id, today)
    class_progress = _get_class_progress(db, organization_id)
    if debt_summary is None:
        raise ValueError("Operational dashboard requires canonical v1 debt summary")
    debts = debt_summary

    return schemas.OperationalDashboardResponse(
        mode="OPERATIONAL",
        organization_name=org_name,
        first_real_schedule_approved_at=first_real_approved_at,
        alerts=alerts,
        resources=resources,
        schedule_health=schedule_health,
        class_progress=class_progress,
        debts=debts,
    )


RANKING_SIZE = 10
PUBLICATION_WARNING_DAYS = 7


async def get_dashboard_insights(
    db: AsyncSession,
    organization_id: int,
    *,
    now: datetime | None = None,
) -> schemas.DashboardInsightsResponse:
    """Tendências semanais, dívida ao longo do ano e rankings de professores."""
    moment = now or datetime.now(UTC)
    logs_enabled, _approval_enabled = await operations.lesson_switches(db, organization_id)
    return await db.run_sync(
        lambda sync_db: _get_insights(sync_db, organization_id, moment, logs_enabled)
    )


def _get_insights(
    db: Session, organization_id: int, now: datetime, logs_enabled: bool
) -> schemas.DashboardInsightsResponse:
    context = db.execute(
        select(
            models.SchedulerSchoolYear.id,
            models.SchedulerSchoolYear.start_date,
            models.SchedulerSchoolYear.timezone,
            SchedulerVersionV1.id,
        )
        .join(
            SchedulerVersionV1,
            (SchedulerVersionV1.organization_id == organization_id)
            & (SchedulerVersionV1.school_year_id == models.SchedulerSchoolYear.id)
            & (SchedulerVersionV1.status == "ACTIVE"),
        )
        .where(
            models.SchedulerSchoolYear.organization_id == organization_id,
            models.SchedulerSchoolYear.is_active.is_(True),
        )
    ).first()
    if context is None:
        return schemas.DashboardInsightsResponse()
    year_id, start_date, timezone, version_id = context
    tz = ZoneInfo(timezone)
    today = now.astimezone(tz).date()
    first_week, last_week = week_start(start_date), week_start(today)

    lessons = _lesson_facts(db, organization_id, version_id, now, today)
    absence, missing = teacher_totals(lessons, now)
    if not logs_enabled:
        missing.clear()  # nobody records lessons, so none is missing a record
    debt_series = weekly_debt(_debt_events(db, organization_id, year_id, tz), first_week, last_week)
    ranked_absence = absence.most_common(RANKING_SIZE)
    ranked_missing = missing.most_common(RANKING_SIZE)
    names = dict(
        db.execute(
            select(models.Teacher.id, models.Teacher.name).where(
                models.Teacher.organization_id == organization_id,
                models.Teacher.id.in_({teacher for teacher, _ in ranked_absence + ranked_missing}),
            )
        ).all()
    )

    def ranking(rows: list[tuple[int, int]]) -> list[schemas.DashboardTeacherRank]:
        return [
            schemas.DashboardTeacherRank(
                teacher_id=teacher_id, teacher_name=names.get(teacher_id, ""), value=value
            )
            for teacher_id, value in rows
        ]

    return schemas.DashboardInsightsResponse(
        as_of_date=today,
        lesson_logs_enabled=logs_enabled,
        weeks=[
            schemas.DashboardWeekPulse(**vars(week) | ({} if logs_enabled else {"missing_logs": 0}))
            for week in weekly_pulse(lessons, first_week, last_week, now)
        ],
        debt_weeks=[
            schemas.DashboardDebtWeek(
                week_start=first_week + timedelta(weeks=index), minutes_by_class=by_class
            )
            for index, by_class in enumerate(debt_series)
        ],
        teacher_absence_minutes=ranking(ranked_absence),
        teacher_missing_logs=ranking(ranked_missing),
        planned_minutes_to_date=dict(planned_minutes_to_date(lessons, today)),
    )


def _lesson_facts(
    db: Session,
    organization_id: int,
    version_id: int,
    now: datetime,
    today: date,
) -> list[LessonFact]:
    rows = db.execute(
        select(
            SchedulerLessonV1.id,
            SchedulerLessonV1.school_date,
            SchedulerLessonV1.ends_at,
            SchedulerLessonV1.physical_minutes,
            SchedulerLessonV1.credit_minutes,
            SchedulerLessonV1.teaching_unit_key,
            LESSON_TEACHER_ID.label("teacher_id"),
            CurricularAssignment.class_id,
            SchedulerLessonLogV1.status,
            SchedulerLessonLogV1.decision,
        )
        .join(
            CurricularAssignment,
            (CurricularAssignment.organization_id == organization_id)
            & (CurricularAssignment.id == SchedulerLessonV1.assignment_id),
        )
        .outerjoin(
            SchedulerLessonLogV1,
            (SchedulerLessonLogV1.organization_id == organization_id)
            & (SchedulerLessonLogV1.lesson_id == SchedulerLessonV1.id),
        )
        .where(
            SchedulerLessonV1.organization_id == organization_id,
            SchedulerLessonV1.version_id == version_id,
            or_(
                SchedulerLessonV1.ends_at <= now,
                SchedulerLessonV1.school_date <= today,
                SchedulerLessonLogV1.status == "OCCURRENCE",
            ),
        )
    ).all()
    return [LessonFact(*row) for row in rows]


def _debt_events(db: Session, organization_id: int, year_id: int, tz: ZoneInfo) -> list[DebtEvent]:
    """Debt ledger movements, dated when they happened in the school's timezone."""
    claim_rows = db.execute(
        select(
            CurricularDebt.id,
            CurricularAssignment.class_id,
            CurricularDebt.origin_date,
            CurricularDebt.created_minutes,
        )
        .join(
            CurricularAssignment,
            (CurricularAssignment.organization_id == organization_id)
            & (CurricularAssignment.id == CurricularDebt.assignment_id)
            & (CurricularAssignment.school_year_id == year_id),
        )
        .where(
            CurricularDebt.organization_id == organization_id,
            or_(
                CurricularDebt.origin.like("lesson-occurrence:%"),
                CurricularDebt.origin.like(occurrences_v1.DEBT_LIKE),
            ),
        )
    ).all()
    if not claim_rows:
        return []
    claims = {
        claim_id: (class_id, origin_date) for claim_id, class_id, origin_date, _ in claim_rows
    }

    def movement(claim_id: int, recorded_at: datetime, minutes: int) -> DebtEvent:
        class_id, origin_date = claims[claim_id]
        # A movement never counts before the absence that created the debt.
        moved_on = max(origin_date, recorded_at.astimezone(tz).date())
        return DebtEvent(claim_id, class_id, moved_on, minutes)

    revisions = db.execute(
        select(
            CurricularDebtRevision.debt_id,
            CurricularDebtRevision.recorded_at,
            CurricularDebtRevision.delta_minutes,
        ).where(
            CurricularDebtRevision.organization_id == organization_id,
            CurricularDebtRevision.debt_id.in_(claims),
        )
    ).all()
    settlements = db.execute(
        select(
            CurricularDebtSettlement.debt_id,
            CurricularExecution.recorded_at,
            CurricularDebtSettlement.minutes,
        )
        .join(
            CurricularExecution,
            (CurricularExecution.organization_id == organization_id)
            & (CurricularExecution.id == CurricularDebtSettlement.execution_id),
        )
        .where(
            CurricularDebtSettlement.organization_id == organization_id,
            CurricularDebtSettlement.debt_id.in_(claims),
        )
    ).all()
    return [
        *(
            DebtEvent(claim_id, class_id, day, minutes)
            for claim_id, class_id, day, minutes in claim_rows
        ),
        *(movement(debt_id, recorded_at, delta) for debt_id, recorded_at, delta in revisions),
        *(
            movement(debt_id, recorded_at, -minutes)
            for debt_id, recorded_at, minutes in settlements
        ),
    ]


def _count(model, *criteria):
    return select(func.count(model.id)).where(*criteria).scalar_subquery()


def _publication_alert(
    row: tuple[bool, date | None, date | None] | None, today: date
) -> tuple[date | None, Literal["EXPIRING", "EXPIRED"] | None]:
    """The last published day and its warning for the panel (F6-D08, F6-R54, F6-R62)."""
    if row is None:
        return None, None
    enabled, hard_end_date, published_until = row
    if not enabled or published_until is None:
        return None, None
    if hard_end_date is not None and published_until >= hard_end_date:
        return published_until, None
    days_left = (published_until - today).days
    if days_left > PUBLICATION_WARNING_DAYS:
        return published_until, None
    return published_until, "EXPIRING" if days_left >= 0 else "EXPIRED"


def _get_overview(
    db: Session,
    organization_id: int,
    today: date,
) -> tuple[schemas.AlertCounts, schemas.ResourceCounts, str, datetime | None]:
    active_lessons = (
        select(SchedulerLessonV1.id)
        .join(
            SchedulerVersionV1,
            (SchedulerVersionV1.id == SchedulerLessonV1.version_id)
            & (SchedulerVersionV1.organization_id == organization_id),
        )
        .where(
            SchedulerLessonV1.organization_id == organization_id,
            SchedulerVersionV1.status == "ACTIVE",
        )
    )
    today_lessons = active_lessons.where(SchedulerLessonV1.school_date == today)
    room_counts = (
        select(
            models.SchoolRoomType.name.label("room_type"),
            func.count(models.Room.id).label("room_count"),
        )
        .join(
            models.SchoolRoomType,
            and_(
                models.SchoolRoomType.organization_id == models.Room.organization_id,
                models.SchoolRoomType.id == models.Room.room_type_id,
            ),
        )
        .where(
            models.Room.organization_id == organization_id,
            models.Room.is_archived.is_(False),
        )
        .group_by(models.SchoolRoomType.name)
        .subquery()
    )
    rooms_by_type = (
        select(func.json_object_agg(room_counts.c.room_type, room_counts.c.room_count))
        .select_from(room_counts)
        .scalar_subquery()
    )
    row = db.execute(
        select(
            models.Organization.name,
            models.Organization.first_real_schedule_approved_at,
            _count(
                SchedulerLessonLogV1,
                SchedulerLessonLogV1.organization_id == organization_id,
                SchedulerLessonLogV1.lesson_id.in_(today_lessons),
                SchedulerLessonLogV1.status == "OCCURRENCE",
                SchedulerLessonLogV1.decision.is_(None),
            ),
            _count(
                SchedulerLessonLogV1,
                SchedulerLessonLogV1.organization_id == organization_id,
                SchedulerLessonLogV1.lesson_id.in_(active_lessons),
                SchedulerLessonLogV1.status == "OCCURRENCE",
                SchedulerLessonLogV1.decision.is_(None),
            ),
            _count(
                SchedulerLessonLogV1,
                SchedulerLessonLogV1.organization_id == organization_id,
                SchedulerLessonLogV1.status == "SUBMITTED",
            )
            + _count(
                models.LessonLog,
                models.LessonLog.organization_id == organization_id,
                models.LessonLog.status == models.LessonLogStatus.SUBMITTED,
            ),
            _count(
                SchedulerProposalV1,
                SchedulerProposalV1.organization_id == organization_id,
                SchedulerProposalV1.status == "PENDING",
            ),
            _count(
                SchedulerLessonLogV1,
                SchedulerLessonLogV1.organization_id == organization_id,
                SchedulerLessonLogV1.lesson_id.in_(today_lessons),
                SchedulerLessonLogV1.status == "OCCURRENCE",
                SchedulerLessonLogV1.decision == "SUBSTITUTED",
            ),
            _count(models.Teacher, models.Teacher.organization_id == organization_id),
            _count(
                models.Class,
                models.Class.organization_id == organization_id,
                models.Class.is_archived.is_(False),
            ),
            _count(
                models.Course,
                models.Course.organization_id == organization_id,
                models.Course.is_archived.is_(False),
            ),
            _count(
                models.Subject,
                models.Subject.organization_id == organization_id,
                models.Subject.is_archived.is_(False),
            ),
            _count(
                models.Room,
                models.Room.organization_id == organization_id,
                models.Room.is_archived.is_(False),
            ),
            rooms_by_type,
            _count(
                SchedulerLessonLogV1,
                SchedulerLessonLogV1.organization_id == organization_id,
                SchedulerLessonLogV1.lesson_id.in_(
                    active_lessons.where(SchedulerLessonV1.school_date >= today)
                ),
                SchedulerLessonLogV1.status == "OCCURRENCE",
                SchedulerLessonLogV1.decision.is_(None),
            ),
            select(func.min(SchedulerLessonV1.school_date))
            .join(
                SchedulerLessonLogV1,
                (SchedulerLessonLogV1.organization_id == organization_id)
                & (SchedulerLessonLogV1.lesson_id == SchedulerLessonV1.id),
            )
            .where(
                SchedulerLessonV1.id.in_(active_lessons),
                SchedulerLessonLogV1.status == "OCCURRENCE",
                SchedulerLessonLogV1.decision.is_(None),
            )
            .scalar_subquery(),
            select(func.min(SchedulerLessonV1.school_date))
            .join(
                SchedulerLessonLogV1,
                (SchedulerLessonLogV1.organization_id == organization_id)
                & (SchedulerLessonLogV1.lesson_id == SchedulerLessonV1.id),
            )
            .where(
                SchedulerLessonLogV1.organization_id == organization_id,
                SchedulerLessonLogV1.status == "SUBMITTED",
            )
            .scalar_subquery(),
        ).where(models.Organization.id == organization_id)
    ).one()
    publication_row = db.execute(
        select(
            models.OrganizationSettings.publish_by_periods_enabled,
            models.SchedulerSchoolYear.hard_end_date,
            models.SchedulerSchoolYearState.published_until,
        )
        .select_from(models.OrganizationSettings)
        .outerjoin(
            models.SchedulerSchoolYear,
            and_(
                models.SchedulerSchoolYear.organization_id
                == models.OrganizationSettings.organization_id,
                models.SchedulerSchoolYear.is_active.is_(True),
            ),
        )
        .outerjoin(
            models.SchedulerSchoolYearState,
            and_(
                models.SchedulerSchoolYearState.organization_id
                == models.SchedulerSchoolYear.organization_id,
                models.SchedulerSchoolYearState.school_year_id == models.SchedulerSchoolYear.id,
            ),
        )
        .where(models.OrganizationSettings.organization_id == organization_id)
    ).first()
    published_until, publication_warning = _publication_alert(publication_row, today)
    return (
        schemas.AlertCounts(
            pending_occurrences_today=row[2],
            pending_occurrences_total=row[3],
            pending_lesson_approvals=row[4],
            pending_drafts=row[5],
            active_substitutions_today=row[6],
            pending_occurrences_upcoming=row[13],
            oldest_pending_occurrence_date=row[14],
            oldest_pending_lesson_date=row[15],
            published_until=published_until,
            publication_warning=publication_warning,
        ),
        schemas.ResourceCounts(
            teachers_count=row[7],
            classes_count=row[8],
            courses_count=row[9],
            subjects_count=row[10],
            rooms_count=row[11],
            rooms_by_type=row[12] or {},
        ),
        row[0],
        row[1],
    )


def _get_v1_schedule_health(
    db: Session,
    organization_id: int,
    today: date,
) -> schemas.ScheduleHealthWidget | None:
    """Health from the v1 published version when it exists (preferred)."""
    version = db.execute(
        select(SchedulerVersionV1.id, SchedulerVersionV1.school_year_id).where(
            SchedulerVersionV1.organization_id == organization_id,
            SchedulerVersionV1.status == "ACTIVE",
        )
    ).first()
    if version is None:
        return None
    version_id, _ = version

    def lessons(*columns):
        return (
            select(*columns)
            .join(
                CurricularAssignment,
                and_(
                    SchedulerLessonV1.organization_id == CurricularAssignment.organization_id,
                    SchedulerLessonV1.school_year_id == CurricularAssignment.school_year_id,
                    SchedulerLessonV1.assignment_id == CurricularAssignment.id,
                ),
            )
            .where(
                SchedulerLessonV1.organization_id == organization_id,
                SchedulerLessonV1.version_id == version_id,
            )
        )

    summary = db.execute(
        lessons(
            func.count(SchedulerLessonV1.id),
            func.count(func.distinct(CurricularAssignment.class_id)),
            func.count(func.distinct(LESSON_TEACHER_ID)),
            func.min(SchedulerLessonV1.school_date),
            func.max(SchedulerLessonV1.school_date),
            func.count(
                func.distinct(
                    case((models.Class.is_archived.is_(True), CurricularAssignment.class_id))
                )
            ),
        ).join(
            models.Class,
            and_(
                models.Class.organization_id == CurricularAssignment.organization_id,
                models.Class.id == CurricularAssignment.class_id,
            ),
        )
    ).one()
    (
        blocks_count,
        classes_total,
        teachers_total,
        period_start,
        period_end,
        classes_archived,
    ) = summary
    if not blocks_count:
        return None

    week_start_day = today - timedelta(days=today.weekday())
    week_end_day = week_start_day + timedelta(days=6)
    weekly_counts = dict(
        db.execute(
            lessons(CurricularAssignment.class_id, func.count(SchedulerLessonV1.id))
            .where(
                SchedulerLessonV1.school_date >= week_start_day,
                SchedulerLessonV1.school_date <= week_end_day,
            )
            .group_by(CurricularAssignment.class_id)
        ).all()
    )

    # Joint lessons of one group share a unit key: the teacher teaches them once.
    occupancy = case(
        (SchedulerLessonV1.teaching_unit_key.like("J:%"), SchedulerLessonV1.teaching_unit_key),
        else_=func.concat(literal("#"), cast(SchedulerLessonV1.id, String)),
    )
    teacher_conflicts = (
        lessons(
            LESSON_TEACHER_ID.label("teacher_id"),
            SchedulerLessonV1.school_date.label("school_date"),
            SchedulerLessonV1.starts_at.label("starts_at"),
            SchedulerLessonV1.ends_at.label("ends_at"),
        )
        .group_by(
            LESSON_TEACHER_ID,
            SchedulerLessonV1.school_date,
            SchedulerLessonV1.starts_at,
            SchedulerLessonV1.ends_at,
        )
        .having(func.min(occupancy) != func.max(occupancy))
        .subquery()
    )
    class_conflicts = (
        lessons(
            CurricularAssignment.class_id.label("class_id"),
            SchedulerLessonV1.school_date.label("school_date"),
            SchedulerLessonV1.starts_at.label("starts_at"),
            SchedulerLessonV1.ends_at.label("ends_at"),
        )
        .group_by(
            CurricularAssignment.class_id,
            SchedulerLessonV1.school_date,
            SchedulerLessonV1.starts_at,
            SchedulerLessonV1.ends_at,
        )
        .having(func.count(SchedulerLessonV1.id) > 1)
        .subquery()
    )
    duplicate_teacher_slots = db.scalar(select(func.count()).select_from(teacher_conflicts))
    duplicate_class_slots = db.scalar(select(func.count()).select_from(class_conflicts))

    conflicting_lessons: list[schemas.ScheduleConflictLesson] = []
    if duplicate_teacher_slots or duplicate_class_slots:
        conflict_rows = db.execute(
            select(
                SchedulerLessonV1.id.label("lesson_id"),
                LESSON_TEACHER_ID.label("teacher_id"),
                SchedulerLessonV1.school_date,
                SchedulerLessonV1.starts_at,
                SchedulerLessonV1.ends_at,
                models.Class.name.label("class_name"),
                models.Teacher.name.label("teacher_name"),
                models.Subject.name.label("subject_name"),
            )
            .join(
                CurricularAssignment,
                and_(
                    SchedulerLessonV1.organization_id == CurricularAssignment.organization_id,
                    SchedulerLessonV1.school_year_id == CurricularAssignment.school_year_id,
                    SchedulerLessonV1.assignment_id == CurricularAssignment.id,
                ),
            )
            .join(
                models.Class,
                and_(
                    models.Class.organization_id == CurricularAssignment.organization_id,
                    models.Class.id == CurricularAssignment.class_id,
                ),
            )
            .join(
                models.Teacher,
                and_(
                    models.Teacher.organization_id == CurricularAssignment.organization_id,
                    models.Teacher.id == LESSON_TEACHER_ID,
                ),
            )
            .join(
                models.Subject,
                and_(
                    models.Subject.organization_id == CurricularAssignment.organization_id,
                    models.Subject.id == CurricularAssignment.subject_id,
                ),
            )
            .outerjoin(
                teacher_conflicts,
                and_(
                    teacher_conflicts.c.teacher_id == LESSON_TEACHER_ID,
                    teacher_conflicts.c.school_date == SchedulerLessonV1.school_date,
                    teacher_conflicts.c.starts_at == SchedulerLessonV1.starts_at,
                    teacher_conflicts.c.ends_at == SchedulerLessonV1.ends_at,
                ),
            )
            .outerjoin(
                class_conflicts,
                and_(
                    class_conflicts.c.class_id == CurricularAssignment.class_id,
                    class_conflicts.c.school_date == SchedulerLessonV1.school_date,
                    class_conflicts.c.starts_at == SchedulerLessonV1.starts_at,
                    class_conflicts.c.ends_at == SchedulerLessonV1.ends_at,
                ),
            )
            .where(
                SchedulerLessonV1.organization_id == organization_id,
                SchedulerLessonV1.version_id == version_id,
                or_(
                    teacher_conflicts.c.teacher_id.is_not(None),
                    class_conflicts.c.class_id.is_not(None),
                ),
            )
            .order_by(
                SchedulerLessonV1.school_date,
                SchedulerLessonV1.starts_at,
                SchedulerLessonV1.id,
            )
        ).all()
        conflicting_lessons = [
            schemas.ScheduleConflictLesson(
                lesson_id=row.lesson_id,
                class_name=row.class_name,
                teacher_id=row.teacher_id,
                teacher_name=row.teacher_name,
                subject_name=row.subject_name,
                school_date=row.school_date,
                starts_at=row.starts_at,
                ends_at=row.ends_at,
            )
            for row in conflict_rows
        ]

    # The annual denominator is the population present in the approved version,
    # not every assignment configured for the school year.
    values = list(weekly_counts.values())
    week_total = sum(values)
    mean = week_total / classes_total if classes_total else 0.0
    variance = (
        sum((count - mean) ** 2 for count in values) / classes_total if classes_total > 1 else 0.0
    )
    return schemas.ScheduleHealthWidget(
        generation_id=f"v1-{version_id}",
        conflicting_lessons=conflicting_lessons,
        blocks_count=blocks_count,
        classes_total=classes_total,
        classes_archived=classes_archived,
        classes_empty_week=classes_total - len(weekly_counts),
        week_slots_avg=round(mean, 1),
        duplicate_teacher_slots=duplicate_teacher_slots,
        duplicate_class_slots=duplicate_class_slots,
        weekly_fairness_spread=round(variance**0.5, 1),
        teacher_week_slots_avg=(round(week_total / teachers_total, 1) if teachers_total else 0.0),
        annual_class_average=round(blocks_count / classes_total, 1) if classes_total else 0.0,
        annual_teacher_average=(round(blocks_count / teachers_total, 1) if teachers_total else 0.0),
        teachers_total=teachers_total,
        period_start=period_start,
        period_end=period_end,
    )


def _get_class_progress(
    db: Session,
    organization_id: int,
) -> list[schemas.ClassProgressSummary]:
    active_year = (
        select(models.SchedulerSchoolYear.id)
        .where(
            models.SchedulerSchoolYear.organization_id == organization_id,
            models.SchedulerSchoolYear.is_active.is_(True),
        )
        .scalar_subquery()
    )
    # Minutes given per class, subject and module: a class subject can have one
    # assignment for each teacher of its modules, so the credit is summed across them.
    ledger = (
        select(
            CurricularAssignment.class_id.label("class_id"),
            CurricularAssignment.subject_id.label("subject_id"),
            CurricularExecutionCredit.module_id.label("module_id"),
            func.sum(CurricularExecutionCredit.delta_minutes).label("minutes"),
        )
        .join(
            CurricularExecution,
            (CurricularExecution.id == CurricularExecutionCredit.execution_id)
            & (CurricularExecution.organization_id == organization_id),
        )
        .join(
            CurricularAssignment,
            (CurricularAssignment.id == CurricularExecution.assignment_id)
            & (CurricularAssignment.organization_id == organization_id)
            & (CurricularAssignment.school_year_id == active_year),
        )
        .where(CurricularExecutionCredit.organization_id == organization_id)
        .group_by(
            CurricularAssignment.class_id,
            CurricularAssignment.subject_id,
            CurricularExecutionCredit.module_id,
        )
        .subquery()
    )
    required_expr = func.coalesce(
        models.class_subject_module.c.required_minutes,
        models.Module.required_minutes,
    )
    completed_expr = func.greatest(
        0,
        func.least(func.coalesce(ledger.c.minutes, 0), func.coalesce(required_expr, 0)),
    )
    rows = db.execute(
        select(
            models.Class.id,
            models.Class.name,
            models.Class.grade_level,
            models.Course.id,
            models.Course.name,
            func.coalesce(func.sum(completed_expr), 0),
            func.coalesce(func.sum(required_expr), 0),
        )
        .select_from(models.Class)
        .join(models.Course, models.Class.course_id == models.Course.id)
        # The live selection is authoritative: the projection is rebuilt only
        # on generation, so a module deselected or reselected since then must
        # already leave or rejoin the catalogue total without waiting for a new
        # sync. The executed minutes come from the v1 ledger, not the stale
        # requirement rows.
        .outerjoin(
            models.ClassSubjectLink,
            (models.ClassSubjectLink.organization_id == organization_id)
            & (models.ClassSubjectLink.class_id == models.Class.id)
            & (models.ClassSubjectLink.grade_level == models.Class.grade_level),
        )
        .outerjoin(
            models.class_subject_module,
            (models.class_subject_module.c.organization_id == organization_id)
            & (models.class_subject_module.c.class_subject_link_id == models.ClassSubjectLink.id),
        )
        .outerjoin(
            models.Module,
            (models.Module.organization_id == organization_id)
            & (models.Module.id == models.class_subject_module.c.module_id),
        )
        .outerjoin(
            ledger,
            (ledger.c.class_id == models.Class.id)
            & (ledger.c.subject_id == models.ClassSubjectLink.subject_id)
            & (ledger.c.module_id == models.Module.id),
        )
        .where(models.Class.organization_id == organization_id, models.Class.is_archived.is_(False))
        .group_by(
            models.Class.id,
            models.Class.name,
            models.Class.grade_level,
            models.Course.id,
            models.Course.name,
        )
    ).all()
    return [
        schemas.ClassProgressSummary(
            class_id=row[0],
            class_name=row[1],
            grade_level=row[2],
            course_id=row[3],
            course_name=row[4],
            overall_percentage=(
                min(100.0, round(int(row[5]) / int(row[6]) * 100, 1)) if row[6] else 0.0
            ),
            completed_hours=round(int(row[5]) / 60, 1),
            total_hours=round(int(row[6]) / 60, 1),
        )
        for row in rows
    ]
