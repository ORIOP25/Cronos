"""Build the immutable planning snapshot from persisted school data.

The builder is the only production reader that turns relational records into
domain values. It resolves the active school year, the joint room eligibility,
the executed ledger, the open debt, the published baseline and the physical
unavailability. It never writes and never consults a global clock: the caller
injects ``school_today`` and ``now_utc``.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence, Set
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta
from functools import partial
from types import MappingProxyType, SimpleNamespace
from typing import NamedTuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import ColumnElement, Row, and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app import models
from app.core.task_keys import DEFAULT_REPAIR_WINDOW_DAYS, resolve_repair_window_days
from app.scheduler.application.publishing import WARNING_PAST_LESSON_WITHOUT_CREDIT
from app.scheduler.domain.availability_marks import AvailabilityMark, alternation_week, mark_at
from app.scheduler.domain.block_shape import AssignmentShape
from app.scheduler.domain.calendar import (
    INTERNSHIP_FLOW_EVENT_TYPE,
    Period,
    blocked_dates_by_class,
    event_dates,
    grid_dates,
    is_physically_protected,
    normalize_period,
    protected_grid_dates,
)
from app.scheduler.domain.candidate import (
    DEFAULT_TRAVEL_MINUTES,
    Assignment,
    CandidateSchedule,
    ClassBuildingDayRule,
    GridSlot,
    HomeRoom,
    LunchRule,
    PlanningSnapshot,
    ScheduledLesson,
    SchedulingStrategy,
    SwapGap,
    TeacherPresenceRule,
    Unavailability,
    UnavailableResource,
    building_of_class_on,
    hand_over_future_lessons,
    rooms_in_shared_use,
    shared_rooms,
    split_consumed_lessons,
    split_uncredited_lessons,
)
from app.scheduler.domain.candidate_validation import concentration_pairs, local_interval
from app.scheduler.domain.capacity import (
    debt_after_published_period,
    debt_after_substitutions,
    release_reason_from_window,
    unreservable_debt_assignments,
)
from app.scheduler.domain.day_swap import (
    DaySwap,
    relocate_swapped_lessons,
    swap_gaps,
)
from app.scheduler.domain.debt import RecoveryAllocation
from app.scheduler.domain.demand import progress_after
from app.scheduler.domain.grid_versions import (
    GridVersionRef,
    select_effective_grid_version,
)
from app.scheduler.domain.group_slots import (
    GroupClass,
    StudentGroupNeed,
    linked_units,
    plan_groups,
)
from app.scheduler.domain.manual_edit import Occupied
from app.scheduler.domain.planned_credit import HandSetHours
from app.scheduler.domain.priorities import school_priority_weights
from app.scheduler.domain.projection import (
    FutureLesson,
    ModuleRequirement,
    ModuleSlice,
    project_module_slices,
)
from app.scheduler.domain.published_changes import (
    DAY_SWAP,
    DEFERRED_DEBT_MESSAGE,
    MODULE_RETIRED_OR_SHORTENED,
    unresolved_lesson_cause,
)
from app.scheduler.domain.recovery import RecoveryPolicy
from app.scheduler.domain.role_capacity import (
    DEFAULT_ROLE_MARGIN_PERCENT,
    DEFAULT_ROLE_WEEKS_PER_YEAR,
    ProtectedRoleSlot,
    TeacherMeeting,
    TeacherRole,
    iso_week_of,
)
from app.scheduler.domain.room_eligibility import assess_room_eligibility
from app.scheduler.domain.rule_primitives import GroupLesson, SchoolRuleSet
from app.scheduler.domain.rule_shortfalls import ScheduleException
from app.scheduler.domain.school_rules import RuleKind, TargetKind
from app.scheduler.domain.serialization import payload_digest, period_to_dict, snapshot_to_dict
from app.scheduler.domain.teacher_limits import remaining_limits
from app.scheduler.domain.teacher_presence import teacher_lunch_blocks
from app.scheduler.domain.teaching_units import (
    AssignmentPlan,
    JointGroupPlan,
    TeachingUnitPlan,
    build_teaching_units,
    map_claim_units,
)
from app.scheduler.infrastructure import publication
from app.scheduler.infrastructure.group_lessons import load_group_lessons
from app.scheduler.infrastructure.models import (
    CurricularAssignment,
    CurricularRequirement,
    SchedulerClassDeadlineAuthorization,
    SchedulerLessonLogV1,
    SchedulerLessonSliceV1,
    SchedulerLessonV1,
    SchedulerRecoveryReservationV1,
    SchedulerVersionV1,
)
from app.scheduler.infrastructure.operations import substitution_left_to_add
from app.scheduler.infrastructure.progress import (
    load_hand_set_hours,
    load_open_debt,
    load_planning_requirements,
)
from app.scheduler.infrastructure.rule_translation import (
    Directory,
    LessonScope,
    RuleAssignment,
    RuleScope,
    SwappedDays,
    load_class_hour_rules,
    load_school_rules,
    load_target_directory,
    subject_window_hours,
    translate_rules,
)
from app.scheduler.infrastructure.steady_reads import steady
from app.services.student_group_policy import confirmation_reasons, group_targets


class SnapshotConfigurationError(ValueError):
    """The persisted configuration cannot produce a valid planning snapshot."""

    def __init__(
        self,
        code: str,
        message: str,
        public_context: Mapping[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.public_context = dict(public_context or {})


def recovery_policy(snapshot: PlanningSnapshot) -> RecoveryPolicy:
    """Explicit experimental policy; calibration is W11 work.

    The coefficients are versioned and stored with every proposal. They are not
    a silent production default: W11 either confirms or replaces this policy.
    """
    days = max(1, (snapshot.preferred_end_date - snapshot.origin).days)
    return RecoveryPolicy(
        version="v1-uncalibrated",
        daily_slopes=tuple(range(1, days + 1)),
        disruption_weight=1,
        move_cost=10,
        insert_cost=12,
        remove_cost=15,
        room_change_cost=3,
        urgency_horizon_days=10,
        urgency_slope=1,
        recurrence_penalty=1,
    )


@dataclass(frozen=True)
class SnapshotBundle:
    """Snapshot, concrete periods and the revisions observed while loading."""

    snapshot: PlanningSnapshot
    periods: tuple[Period, ...]
    base_version_id: int | None
    base_lesson_ids: Mapping[int, int]  # Stable domain identity -> database lesson ID.
    input_revision: int
    planning_revision: int
    digest: str
    policy: RecoveryPolicy | None
    # Teaching-unit keys and their accounting (per class) assignment ids. The
    # domain ``assignment_id`` is a unit id; persistence maps it back to the
    # real per-class assignment FKs through ``unit_accounting`` (WBS 3.2.1/3.8.1).
    unit_keys: Mapping[str, int] = field(default_factory=dict)
    unit_accounting: Mapping[int, tuple[int, ...]] = field(default_factory=dict)
    # The group lessons of the active version, for the diff. Outside the snapshot and digest.
    published_groups: tuple[GroupLesson, ...] = ()
    # Published lessons that change (W07): the active lessons, their causes and the
    # publication boundary. Outside the snapshot and digest.
    published_lessons: tuple[ScheduledLesson, ...] = ()
    published_until: date | None = None
    published_release_reasons: Mapping[int, str] = field(default_factory=dict)
    published_class_ids: Mapping[int, tuple[int, ...]] = field(default_factory=dict)
    published_subject_ids: Mapping[int, int | None] = field(default_factory=dict)
    # Debt that only the published days made impossible (W22). Outside the digest.
    deferred_published_debt: tuple[dict[str, object], ...] = ()
    # Accounting (per-class) assignment id -> class id, and per logical lesson
    # the database row id of each class sibling. Persistence maps every written
    # row back to a real assignment FK and links each sister to its own source.
    accounting_classes: Mapping[int, int] = field(default_factory=dict)
    base_lesson_classes: Mapping[int, Mapping[int, int]] = field(default_factory=dict)
    # Last adjustment by hand, per unit. Outside the snapshot and the digest.
    hand_set: HandSetHours = HandSetHours()
    # Published lessons that stay in the protected days with no hours left for them.
    extra_lessons: tuple[ScheduleException, ...] = ()
    extra_lesson_ids: frozenset[int] = frozenset()
    # One code per past lesson kept as history without credit. Outside the
    # snapshot, so the digest of a school without such lessons stays unchanged.
    warnings: tuple[str, ...] = ()
    # Published lessons that ``baseline_lessons`` does not hold. Only with a scope.
    outside_plan: tuple[Occupied, ...] = ()

    @property
    def baseline(self) -> CandidateSchedule | None:
        if self.base_version_id is None:
            return None
        return CandidateSchedule(self.snapshot.baseline_lessons)


@dataclass(frozen=True)
class SnapshotScope:
    """The part of the year that one edit by hand needs (W04).

    ``dates`` are whole school weeks. Every lesson of the units that teach
    ``assignment_ids`` or ``class_ids`` is loaded, and of the units in order with them.
    """

    dates: frozenset[date]
    assignment_ids: frozenset[int] = frozenset()
    class_ids: frozenset[int] = frozenset()


@dataclass(frozen=True)
class _CalendarData:
    grid_slots: tuple[GridSlot, ...]
    periods: tuple[Period, ...]
    blocked_dates: frozenset[date]
    class_blocked_dates: Mapping[int, frozenset[date]]
    periods_by_signature: Mapping[tuple[int | None, int, time, time], tuple[Period, ...]]
    periods_by_date: Mapping[date, tuple[Period, ...]]
    signature_by_timeslot: Mapping[int, tuple[int | None, int, time, time]]
    timeslots_by_signature: Mapping[tuple[int | None, int, time, time], frozenset[int]]


async def load_snapshot(
    db: AsyncSession,
    organization_id: int,
    *,
    strategy: SchedulingStrategy,
    now_utc: datetime,
    school_year_id: int | None = None,
    grid_version_id: int | None = None,
    group_lessons: Sequence[GroupLesson] | None = None,
    scope: SnapshotScope | None = None,
) -> SnapshotBundle:
    """Read the current school state into a planning snapshot.

    ``grid_version_id`` pins a pending grid version (grid-change proposals);
    without it the active version for the current school date applies.
    ``group_lessons`` are the ones a generation chose; without them they are chosen now.

    With ``scope`` the snapshot describes the published timetable around one edit: no
    lesson is released, moved or chosen, and there is no digest. It never generates and
    never publishes.
    """
    if type(strategy) is not SchedulingStrategy:
        raise SnapshotConfigurationError("INVALID_STRATEGY", "Estratégia de geração inválida.")
    if type(now_utc) is not datetime or now_utc.utcoffset() is None:
        raise SnapshotConfigurationError("INVALID_CLOCK", "Relógio de planeamento inválido.")
    year = await db.scalar(
        select(models.SchedulerSchoolYear).where(
            models.SchedulerSchoolYear.organization_id == organization_id,
            (
                models.SchedulerSchoolYear.id == school_year_id
                if school_year_id is not None
                else models.SchedulerSchoolYear.is_active.is_(True)
            ),
        )
    )
    if year is None:
        raise SnapshotConfigurationError(
            "SCHOOL_YEAR_NOT_CONFIGURED", "O ano letivo ativo não está configurado."
        )
    if year.preferred_end_date is None:
        raise SnapshotConfigurationError(
            "PREFERRED_END_DATE_NOT_CONFIGURED",
            "A data preferencial de conclusão do ano letivo não está definida.",
        )
    state = await db.scalar(
        select(models.SchedulerSchoolYearState).where(
            models.SchedulerSchoolYearState.organization_id == organization_id,
            models.SchedulerSchoolYearState.school_year_id == year.id,
        )
    )
    if state is None:
        raise SnapshotConfigurationError(
            "SCHOOL_YEAR_NOT_CONFIGURED", "O estado de planeamento do ano letivo não existe."
        )
    try:
        zone = ZoneInfo(year.timezone)
    except (ZoneInfoNotFoundError, TypeError, ValueError) as exc:
        raise SnapshotConfigurationError(
            "INVALID_TIMEZONE", "O fuso horário da escola é inválido."
        ) from exc

    authorized_ids = frozenset(
        (
            await db.scalars(
                select(SchedulerClassDeadlineAuthorization.class_id).where(
                    SchedulerClassDeadlineAuthorization.organization_id == organization_id,
                    SchedulerClassDeadlineAuthorization.school_year_id == year.id,
                )
            )
        ).all()
    )
    buildings = await _load_buildings(db, organization_id)
    legacy_buildings = len(buildings) <= 1
    calendar = await _load_calendar(
        db,
        organization_id,
        year,
        strategy=strategy,
        school_today=now_utc.astimezone(zone).date(),
        grid_version_id=grid_version_id,
        has_authorized_classes=bool(authorized_ids),
        buildings=buildings,
        legacy_buildings=legacy_buildings,
    )
    lengths = Counter(row.duration_minutes for row in calendar.periods)
    if scope is not None:
        calendar = _calendar_within(calendar, scope.dates)
    assignments, requirements, executed = await _load_assignments(db, organization_id, year.id)
    accounting_subjects = {row.id: row.subject_id for row in assignments}
    building_days = () if legacy_buildings else await load_class_building_days(db, organization_id)
    student_groups, group_directory = await _load_student_groups(db, organization_id)
    class_building_ids, room_building = await _load_building_maps(
        db,
        organization_id,
        {row.class_id for row in assignments}
        | {row.class_id for group in student_groups for row in group.classes},
        legacy_buildings,
    )
    building_grid = (
        {}
        if legacy_buildings
        else {building.id: building.id for building in buildings if building.has_own_grid}
    )
    venue_room_ids = (
        frozenset() if legacy_buildings else await load_shared_room_ids(db, organization_id)
    )
    active_version = await db.scalar(
        select(SchedulerVersionV1).where(
            SchedulerVersionV1.organization_id == organization_id,
            SchedulerVersionV1.school_year_id == year.id,
            SchedulerVersionV1.status == "ACTIVE",
        )
    )
    if strategy is SchedulingStrategy.ADAPTIVE_RECOVERY and active_version is None:
        raise SnapshotConfigurationError(
            "ACTIVE_VERSION_REQUIRED", "Não existe horário publicado para reparar."
        )
    if (
        strategy is SchedulingStrategy.COMPLETE_GENERATION
        and active_version is not None
        and grid_version_id is None
    ):
        raise SnapshotConfigurationError(
            "ACTIVE_VERSION_PUBLISHED",
            "Já existe um horário publicado. A primeira geração não o pode substituir.",
        )
    published_groups = await load_group_lessons(
        db,
        organization_id,
        year.id,
        active_version.id if active_version is not None else None,
        year.timezone,
    )
    if scope is not None:
        published_groups = tuple(
            row for row in published_groups if row.period.school_date in scope.dates
        )
        group_lessons = published_groups
    hand_set = await load_hand_set_hours(db, organization_id, year.id)
    operational_unavailable, operational_demand = await _load_operational_reservations(
        db, organization_id, year.id, year.timezone, hand_set
    )
    executed = _apply_operational_demand(executed, requirements, operational_demand)
    groups = await _load_joint_groups(
        db, organization_id, _assignment_ids_by_class_subject(assignments)
    )
    published_unit_keys = await _load_published_unit_keys(
        db, organization_id, year.id, active_version
    )
    domain_assignments, unit_plan, executed, home_rooms = await _build_assignments(
        db,
        organization_id,
        assignments,
        requirements,
        executed,
        groups,
        published_unit_keys,
    )
    room_facts = await _load_room_facts(db, organization_id, domain_assignments)
    unit_accounting = {
        unit_id: tuple(payers) for unit_id, payers in unit_plan.accounting_assignments.items()
    }
    inactive_teacher_ids = await _load_inactive_teacher_ids(
        db,
        organization_id,
        frozenset(row.teacher_id for row in domain_assignments),
    )
    (
        lunch_rule,
        travel_minutes,
        role_weeks_per_year,
        role_margin_percent,
    ) = await _load_grid_settings(db, organization_id)
    school_rules = await load_school_rules(db, organization_id)
    # Only the rules the engine reports back to the school need their names.
    named = [
        rule
        for rule in school_rules
        if rule.kind
        in (
            RuleKind.UNAVAILABLE,
            RuleKind.TEACHER_HOURS,
            RuleKind.TEACHER_DAYS,
            RuleKind.NO_LESSONS,
            RuleKind.SUBJECT_WINDOW,
            RuleKind.MAX_SIMULTANEOUS,
            RuleKind.ROOM_REQUIRED,
            RuleKind.ROOM_PREFERRED,
            RuleKind.ROOM_RESERVED,
            RuleKind.ROOM_FORBIDDEN,
            RuleKind.ROOM_EXCEPTION,
            RuleKind.FIXED_LESSON,
        )
    ]
    rule_scope = RuleScope(
        lesson_minutes=lengths.most_common(1)[0][0] if lengths else 60,
        names={
            key: info.name
            for key, info in (await load_target_directory(db, organization_id, named)).items()
        },
        timezone_name=year.timezone,
        dates=tuple(sorted(calendar.periods_by_date)),
        assignments=domain_assignments,
        building_on=partial(building_of_class_on, building_days, class_building_ids),
        has_buildings=not legacy_buildings,
        block_shapes=await load_block_shapes(db, organization_id, domain_assignments),
        class_hours=await load_class_hour_rules(
            db, organization_id, has_buildings=not legacy_buildings
        ),
        periods_by_date=_slot_periods(calendar),
        grid_building_on=lambda class_id, day: _grid_building_for(
            building_of_class_on(building_days, class_building_ids, class_id, day),
            class_building_ids.get(class_id),
            building_grid,
        ),
        precedences=unit_plan.precedences,
        room_building=room_building,
        own_grid_buildings=frozenset(building_grid),
        **room_facts,
    )
    rule_effects = translate_rules(school_rules, rule_scope)
    group_windows = subject_window_hours(
        school_rules,
        rule_scope,
        [
            LessonScope(
                group.id,
                group.teacher_id,
                group.subject_id,
                tuple(sorted(row.class_id for row in group.classes)),
            )
            for group in student_groups
        ],
    )
    loaded = await _load_unavailability(
        db,
        organization_id,
        swapped_days=rule_effects.swapped_days,
        calendar=calendar,
        lunch_rule=lunch_rule,
        timezone_name=year.timezone,
        teacher_ids=frozenset(row.teacher_id for row in domain_assignments)
        | {group.teacher_id for group in student_groups},
        class_ids=frozenset(class_id for row in domain_assignments for class_id in row.class_ids)
        | {row.class_id for group in student_groups for row in group.classes},
        meeting_start=year.start_date - timedelta(days=year.start_date.weekday()),
        meeting_end=year.hard_end_date + timedelta(days=6 - year.hard_end_date.weekday()),
    )
    # Which rooms of the places are shared depends on the lessons that are loaded.
    shared_among = partial(
        rooms_in_shared_use,
        venue_room_ids,
        rule_effects.school_rules.pins if rule_effects.school_rules else (),
        usual_rooms={
            row.assignment_id: row.eligible_room_ids or frozenset() for row in domain_assignments
        },
    )
    open_debt, raw_claim_assignments = await load_open_debt(
        db, organization_id, [row.id for row in assignments]
    )
    joint_mode = any(len(row.class_ids) > 1 for row in domain_assignments)
    claim_units = partial(
        map_claim_units,
        unit_plan,
        {row.id: row.class_id for row in assignments},
        open_debt,
        raw_claim_assignments,
    )
    claim_assignments, claim_classes = claim_units()
    school_today = now_utc.astimezone(zone).date()
    teacher_presence = await _load_teacher_presence(
        db, organization_id, {row.teacher_id for row in domain_assignments}
    )
    # The stability window protects only a schedule that is already published.
    # A first generation has no published lessons to preserve, so it must not
    # lose future days to a window that protects nothing.
    stability_dates: frozenset[date] = frozenset()
    pub_dates: frozenset[date] = frozenset()
    published_until: date | None = None
    if active_version is not None:
        stability_dates = _stability_protected_dates(
            year, calendar, school_today, await stability_window(db, organization_id)
        )
        protected_dates = stability_dates
        weekdays = {slot.day_of_week for slot in calendar.grid_slots}
        published_from = max(year.start_date, school_today)
        pub_dates = (
            await publication.published_dates(
                db,
                organization_id,
                grid_dates(published_from, year.hard_end_date, weekdays)
                if published_from <= year.hard_end_date
                else (),
            )
            if weekdays
            else frozenset()
        )
        protected_dates = protected_dates | pub_dates
        if pub_dates:
            visible = await publication.visible_until(db, organization_id)
            if visible.enabled and visible.published_until is not None:
                published_until = visible.published_until
    else:
        protected_dates = frozenset()
    class_ids_by_unit = {unit.unit_id: unit.class_ids for unit in unit_plan.units}
    accounting_classes = {row.id: row.class_id for row in assignments}
    priority_levels = await db.scalar(
        select(models.OrganizationSettings.schedule_priorities).where(
            models.OrganizationSettings.organization_id == organization_id
        )
    )
    # Everything but the published lessons: a day swap needs it to place them.
    draft = partial(
        PlanningSnapshot,
        strategy=strategy,
        origin=year.start_date,
        preferred_end_date=year.preferred_end_date,
        hard_end_date=year.hard_end_date,
        timezone_name=year.timezone,
        grid_slots=calendar.grid_slots,
        assignments=domain_assignments,
        executed_minutes=executed,
        blocked_dates=calendar.blocked_dates,
        class_blocked_dates=calendar.class_blocked_dates,
        soft_unavailable=loaded.soft,
        role_unavailable=loaded.roles,
        protected_dates=protected_dates,
        now_utc=now_utc,
        open_debt_minutes=open_debt,
        claim_assignments=claim_assignments,
        claim_classes=claim_classes if joint_mode else {},
        precedences=unit_plan.precedences,
        active_version_id=active_version.id if active_version is not None else None,
        lunch_rule=lunch_rule,
        teacher_lunch_days=loaded.teacher_lunch_days,
        teacher_lunch_blocks=loaded.teacher_lunch_blocks,
        teacher_presence=teacher_presence,
        home_rooms=home_rooms,
        priority_weights=school_priority_weights(priority_levels),
        authorized_after_preferred_class_ids=authorized_ids,
        inactive_teacher_ids=inactive_teacher_ids,
        class_building_ids=class_building_ids,
        class_building_days=building_days,
        room_building=room_building,
        building_grid=building_grid,
        travel_minutes=travel_minutes,
        role_weeks_per_year=role_weeks_per_year,
        role_margin_percent=role_margin_percent,
        teacher_roles=loaded.teacher_roles,
        protected_role_slots=loaded.protected_role_slots,
        teacher_meetings=loaded.teacher_meetings,
        school_rules=rule_effects.school_rules,
    )
    load_lessons = partial(
        _load_baseline,
        db,
        organization_id,
        year.id,
        zone,
        active_version=active_version,
        now_utc=now_utc,
        protected_dates=protected_dates,
        assignments={row.assignment_id: row for row in domain_assignments},
        executed=executed,
        hand_set=hand_set,
        unit_keys=unit_plan.unit_ids,
        class_ids_by_unit=class_ids_by_unit,
        accounting_classes=accounting_classes,
        units={row.assignment_id: row for row in domain_assignments},
        unit_accounting=unit_accounting,
        calendar=calendar,
        unavailable=(*loaded.hard, *rule_effects.unavailable),
        operational_unavailable=operational_unavailable,
        shared_among=shared_among,
        school_rules=rule_effects.school_rules,
        published_until=published_until,
        accounting_subjects=accounting_subjects,
        draft=draft,
        # A person edits the timetable that is published: the next generation applies the rest.
        swaps=rule_effects.swaps if scope is None else (),
        rule_unavailable=rule_effects.unavailable,
        published_groups=published_groups,
        only=(
            None
            if scope is None
            else _LessonFilter(
                scope.dates,
                _assignments_in_order(scope, draft(unavailable=()), unit_accounting),
                venue_room_ids,
            )
        ),
    )
    loaded_lessons = await load_lessons()
    while loaded_lessons.beyond_plan:
        # A lesson with no hours left is given all the same, like one already in history:
        # read again, so that every rule of the day and of the week counts it.
        loaded_lessons = await load_lessons(
            extra_ids=loaded_lessons.extra_ids | loaded_lessons.beyond_plan
        )
    baseline_lessons = loaded_lessons.baseline
    shared_room_ids = loaded_lessons.shared_room_ids
    open_reservations = [row for row in loaded_lessons.reservations if row.claim_id in open_debt]
    window_lesson_ids = {row.lesson_id for row in loaded_lessons.protected}
    try:
        snapshot = draft(
            unavailable=(
                *loaded.hard,
                *_without_shared_rooms(operational_unavailable, shared_room_ids),
                *rule_effects.unavailable,
                *loaded_lessons.history_unavailable,
            ),
            protected_lessons=loaded_lessons.protected,
            baseline_lessons=baseline_lessons,
            # A lesson already given pays the oldest debt, which may not be the reserved one:
            # only the lessons of the window keep their reservations, the others get new ones.
            reservations=tuple(
                row for row in open_reservations if row.lesson_id in window_lesson_ids
            ),
            reserved_lesson_ids=frozenset(loaded_lessons.db_id_by_identity).difference(
                lesson.lesson_id for lesson in baseline_lessons
            ),
            relocated_from=loaded_lessons.relocated_from,
            swap_gaps=loaded_lessons.swap_gaps,
            school_rules=loaded_lessons.school_rules,
            shared_room_ids=shared_room_ids,
            claim_assignments=claim_units(**_window_credit(loaded_lessons))[0],
        )
    except ValueError as exc:
        raise SnapshotConfigurationError(
            "INVALID_PROTECTED_STATE",
            "O horário publicado é inconsistente com o progresso registado.",
        ) from exc
    # The digest reads what the school asks, not the hours chosen: they depend on the clock.
    digest_payload = snapshot_to_dict(snapshot) if scope is None else {}
    if digest_payload:
        digest_payload["reservations"] = [
            [row.version_id, row.lesson_id, row.claim_id, row.minutes] for row in open_reservations
        ]
        digest_payload["claim_assignments"] = sorted(map(list, claim_assignments.items()))
    needs = _group_needs(
        student_groups,
        group_directory,
        domain_assignments,
        unit_plan.precedences,
        closed=group_windows,
    )
    snapshot = plan_groups(
        snapshot, needs, calendar.periods, published=published_groups, chosen=group_lessons
    )
    unreservable = unreservable_debt_assignments(snapshot) if scope is None else ()
    if unreservable and operational_demand:
        # ponytail: two units of one class subject read the same substitutions.
        planned: Counter[tuple[int, int]] = Counter()
        for unit_id in unreservable:
            for payer in unit_accounting[unit_id]:
                minutes = sum(operational_demand.get(payer, {}).values())
                planned[unit_id, accounting_classes[payer]] += minutes
        snapshot = replace(
            snapshot, open_debt_minutes=debt_after_substitutions(snapshot, planned, open_debt)
        )
        unreservable = unreservable_debt_assignments(snapshot)
    deferred_published_debt: tuple[dict[str, object], ...] = ()
    if unreservable and pub_dates and scope is None:
        outcome = debt_after_published_period(snapshot, stability_dates=stability_dates)
        if outcome is not None:
            reduced_debt, deferred = outcome
            snapshot = replace(snapshot, open_debt_minutes=reduced_debt)
            if deferred:
                deferred_published_debt = await _deferred_published_debt(
                    db, organization_id, snapshot, deferred
                )
            unreservable = unreservable_debt_assignments(snapshot)
    if unreservable:
        raise SnapshotConfigurationError(
            "DEBT_EXCEEDS_RECOVERY_CAPACITY",
            "Há horas em dívida que só poderiam ser recuperadas dentro da janela de estabilidade. "
            "Reduza a janela de estabilidade ou ajuste o progresso da turma.",
            public_context={
                "assignment_ids": sorted(
                    {payer for unit_id in unreservable for payer in unit_accounting[unit_id]}
                )
            },
        )
    # The clock and the derived windows are search parameters, not data: the
    # digest must stay stable between queueing and claiming the same revisions.
    digest_payload.pop("now_utc", None)
    digest_payload.pop("protected_dates", None)
    digest_payload.pop("protected_lessons", None)
    if needs:
        digest_payload["student_groups"] = [_need_row(need) for need in needs]
    digest = (
        ""
        if scope is not None
        else payload_digest(
            {
                "snapshot": digest_payload,
                "periods": sorted(period_to_dict(period) for period in calendar.periods),
                "base_version_id": active_version.id if active_version is not None else None,
            }
        )
    )
    del digest_payload  # Release the digest tree before building the bundle.
    policy = recovery_policy(snapshot) if strategy is SchedulingStrategy.ADAPTIVE_RECOVERY else None
    return SnapshotBundle(
        snapshot=snapshot,
        periods=calendar.periods,
        published_groups=published_groups,
        published_lessons=loaded_lessons.published_lessons,
        published_until=published_until,
        published_release_reasons=loaded_lessons.published_release_reasons,
        published_class_ids=loaded_lessons.published_classes,
        published_subject_ids=loaded_lessons.published_subjects,
        deferred_published_debt=deferred_published_debt,
        base_version_id=active_version.id if active_version is not None else None,
        base_lesson_ids=loaded_lessons.db_id_by_identity,
        input_revision=state.input_revision,
        planning_revision=state.planning_revision,
        digest=digest,
        policy=policy,
        unit_keys=MappingProxyType(dict(unit_plan.unit_ids)),
        unit_accounting=MappingProxyType(dict(unit_accounting)),
        accounting_classes=MappingProxyType(dict(accounting_classes)),
        hand_set=hand_set,
        extra_lessons=await _extra_lessons(
            db, organization_id, loaded_lessons.extra, domain_assignments
        ),
        extra_lesson_ids=loaded_lessons.extra_ids,
        base_lesson_classes=MappingProxyType(
            {
                identity: MappingProxyType(dict(rows))
                for identity, rows in loaded_lessons.classes.items()
            }
        ),
        warnings=(WARNING_PAST_LESSON_WITHOUT_CREDIT,) * loaded_lessons.uncredited_count,
        outside_plan=loaded_lessons.outside_plan,
    )


async def _load_student_groups(
    db: AsyncSession, organization_id: int
) -> tuple[list[models.StudentGroup], Directory]:
    """The student groups that the engine plans: those that need no confirmation."""
    group = models.StudentGroup
    rows = list(
        await db.scalars(
            select(group)
            .options(selectinload(group.classes))
            .where(group.organization_id == organization_id)
            .order_by(group.id)
        )
    )
    if not rows:
        return [], {}
    named = [
        SimpleNamespace(
            targets=[
                SimpleNamespace(kind=kind, id=key)
                for row in rows
                for kind, key in group_targets(row)
            ]
        )
    ]
    directory = await load_target_directory(db, organization_id, named)
    return [row for row in rows if not confirmation_reasons(row, directory)], directory


def _group_needs(
    groups: Sequence[models.StudentGroup],
    directory: Directory,
    assignments: Sequence[Assignment],
    precedences: Sequence[tuple[int, int]],
    *,
    closed: Mapping[int, tuple[Period, ...]] = MappingProxyType({}),
) -> tuple[StudentGroupNeed, ...]:
    needs = []
    for group in groups:
        hours = f"{round(group.weekly_minutes / 60, 2):g}".replace(".", ",")
        unit = "hora" if group.weekly_minutes == 60 else "horas"
        sentence = f"Grupo «{group.name}»: {hours} {unit} por semana"
        classes = []
        for row in sorted(group.classes, key=lambda item: item.class_id):
            if not row.linked or group.subject_id is None:
                classes.append(GroupClass(row.class_id))
                continue
            subject = directory[(TargetKind.SUBJECT, group.subject_id)].name
            name = directory[(TargetKind.CLASS, row.class_id)].name
            classes.append(
                GroupClass(
                    row.class_id,
                    linked_units(assignments, precedences, row.class_id, group.subject_id),
                    f"{sentence}, {subject} ao mesmo tempo na turma {name}",
                )
            )
        needs.append(
            StudentGroupNeed(
                group_id=group.id,
                teacher_id=group.teacher_id,
                room_id=group.room_id,
                sentence=sentence,
                weekly_minutes=group.weekly_minutes,
                lessons_per_day=group.lessons_per_day,
                starts_on=group.starts_on,
                ends_on=group.ends_on,
                subject_id=group.subject_id,
                classes=tuple(classes),
                closed=closed.get(group.id, ()),
            )
        )
    return tuple(needs)


def _need_row(need: StudentGroupNeed) -> list:
    """What the group asks, without names: a rename changes nothing."""
    return [
        need.group_id,
        need.teacher_id,
        need.room_id,
        need.subject_id,
        need.weekly_minutes,
        need.lessons_per_day,
        need.starts_on and need.starts_on.isoformat(),
        need.ends_on and need.ends_on.isoformat(),
        [[row.class_id, list(row.unit_ids)] for row in need.classes],
        # Only with a window, so that the digest of the other schools does not change.
        *([[period_to_dict(row) for row in need.closed]] if need.closed else []),
    ]


def lesson_not_taught(organization_id: int):
    """SQL predicate: the only logs of the lesson row, or of its source, are absences."""
    logs = select(SchedulerLessonLogV1.id).where(
        SchedulerLessonLogV1.organization_id == organization_id,
        or_(
            SchedulerLessonLogV1.lesson_id == SchedulerLessonV1.id,
            SchedulerLessonLogV1.lesson_id == SchedulerLessonV1.source_lesson_id,
        ),
    )
    return and_(
        logs.where(SchedulerLessonLogV1.status == "OCCURRENCE").exists(),
        ~logs.where(SchedulerLessonLogV1.status == "COMPLETED").exists(),
    )


async def _load_untaught_classes(
    db: AsyncSession,
    organization_id: int,
    school_year_id: int,
    version: SchedulerVersionV1,
) -> set[tuple[str, int]]:
    """``(stable key, class)`` of each lesson row that nobody taught to that class."""
    rows = (
        await db.execute(
            select(SchedulerLessonV1.stable_key, CurricularAssignment.class_id)
            .join(
                CurricularAssignment,
                and_(
                    CurricularAssignment.organization_id == organization_id,
                    CurricularAssignment.id == SchedulerLessonV1.assignment_id,
                ),
            )
            .where(
                SchedulerLessonV1.organization_id == organization_id,
                SchedulerLessonV1.school_year_id == school_year_id,
                SchedulerLessonV1.version_id == version.id,
                lesson_not_taught(organization_id),
            )
        )
    ).all()
    return {(key, class_id) for key, class_id in rows}


async def _load_substitute_lessons(
    db: AsyncSession, organization_id: int, school_year_id: int
) -> list[tuple[int, tuple[int, ...], date, int, int, frozenset[int]]]:
    """``(teacher, classes, day, minutes, start, assignments)`` of each active substitution.

    Joint ones come once. ``start`` is the local minute of the day and ``assignments``
    are the curricular assignments the substitute teaches them on.
    """
    rows = (
        await db.execute(
            select(
                models.OperationalScheduleBlock.teacher_id,
                models.OperationalScheduleBlock.date,
                models.OperationalScheduleBlock.class_id,
                models.OperationalScheduleBlock.substitute_curricular_assignment_id,
                models.Timeslot.start_time,
                models.Timeslot.end_time,
            )
            .join(
                SchedulerLessonLogV1,
                (
                    SchedulerLessonLogV1.organization_id
                    == models.OperationalScheduleBlock.organization_id
                )
                & (
                    SchedulerLessonLogV1.id
                    == models.OperationalScheduleBlock.source_v1_lesson_log_id
                ),
            )
            .join(
                models.Timeslot,
                (models.Timeslot.organization_id == models.OperationalScheduleBlock.organization_id)
                & (models.Timeslot.id == models.OperationalScheduleBlock.timeslot_id),
            )
            .where(
                models.OperationalScheduleBlock.organization_id == organization_id,
                models.OperationalScheduleBlock.origin_kind == models.OperationalBlockOrigin.V1,
                models.OperationalScheduleBlock.status == models.OperationalBlockStatus.ACTIVE,
                SchedulerLessonLogV1.school_year_id == school_year_id,
            )
            .order_by(models.OperationalScheduleBlock.id)
        )
    ).all()
    lessons: dict[tuple[int, date, time, time], set[int]] = defaultdict(set)
    taught: dict[tuple[int, date, time, time], set[int]] = defaultdict(set)
    for teacher_id, day, class_id, assignment_id, start, end in rows:
        lessons[(teacher_id, day, start, end)].add(class_id)
        if assignment_id is not None:
            taught[(teacher_id, day, start, end)].add(assignment_id)
    return [
        (
            teacher_id,
            tuple(sorted(classes)),
            day,
            (end.hour - start.hour) * 60 + end.minute - start.minute,
            start.hour * 60 + start.minute,
            frozenset(taught.get((teacher_id, day, start, end), ())),
        )
        for (teacher_id, day, start, end), classes in lessons.items()
    ]


def _class_week_minutes(
    given: Sequence[tuple[int, tuple[int, ...], date, int]], *, since: tuple[int, int]
) -> tuple[tuple[int, int, int, int], ...]:
    """Minutes each class already had in the ISO weeks still being planned."""
    minutes: Counter[tuple[int, int, int]] = Counter()
    for _, class_ids, day, length in given:
        week = iso_week_of(day)
        if week >= since:
            for class_id in class_ids:
                minutes[(class_id, *week)] += length
    return tuple(sorted((*key, value) for key, value in minutes.items()))


async def _load_operational_reservations(
    db: AsyncSession,
    organization_id: int,
    school_year_id: int,
    timezone_name: str,
    hand_set: HandSetHours,
) -> tuple[list[Unavailability], dict[int, dict[int, int]]]:
    """Pending active v1 substitute blocks as physical reservations and planned demand.

    A planned substitution occupies the teacher, the room and the class in its
    period. Its minutes consume the substitute subject demand without entering
    the execution ledger. Once counted (``COMPLETED``), it stops reserving
    resources and demand (F1-R27). The block is a physical fact, so it has no
    building and occupies its resources in every building.
    """
    rows = (
        await db.execute(
            select(
                models.OperationalScheduleBlock,
                models.Timeslot.start_time,
                models.Timeslot.end_time,
                SchedulerLessonV1.credit_minutes,
                SchedulerLessonV1.ends_at,
            )
            .join(
                SchedulerLessonLogV1,
                (
                    SchedulerLessonLogV1.organization_id
                    == models.OperationalScheduleBlock.organization_id
                )
                & (
                    SchedulerLessonLogV1.id
                    == models.OperationalScheduleBlock.source_v1_lesson_log_id
                ),
            )
            .join(
                SchedulerLessonV1,
                (SchedulerLessonV1.organization_id == SchedulerLessonLogV1.organization_id)
                & (SchedulerLessonV1.school_year_id == SchedulerLessonLogV1.school_year_id)
                & (SchedulerLessonV1.id == SchedulerLessonLogV1.lesson_id),
            )
            .join(
                models.Timeslot,
                (models.Timeslot.organization_id == models.OperationalScheduleBlock.organization_id)
                & (models.Timeslot.id == models.OperationalScheduleBlock.timeslot_id),
            )
            .where(
                models.OperationalScheduleBlock.organization_id == organization_id,
                models.OperationalScheduleBlock.origin_kind == models.OperationalBlockOrigin.V1,
                models.OperationalScheduleBlock.status == models.OperationalBlockStatus.ACTIVE,
                models.OperationalScheduleBlock.execution_status
                != models.OperationalBlockExecutionStatus.COMPLETED,
                SchedulerLessonLogV1.school_year_id == school_year_id,
            )
            .order_by(models.OperationalScheduleBlock.id)
        )
    ).all()
    unavailable: list[Unavailability] = []
    demand: dict[int, dict[int, int]] = defaultdict(dict)
    for block, start_time, end_time, credit_minutes, ends_at in rows:
        period = normalize_period(block.date, start_time, end_time, timezone_name)
        for resource_type, resource_id in (
            (UnavailableResource.TEACHER, block.teacher_id),
            (UnavailableResource.ROOM, block.room_id),
            (UnavailableResource.CLASS, block.class_id),
        ):
            if resource_id:
                unavailable.append(
                    Unavailability(resource_type, int(resource_id), period, origin="substitution")
                )
        assignment_id = block.substitute_curricular_assignment_id
        if assignment_id is None or block.module_id is None:
            continue
        if substitution_left_to_add(hand_set, block, (), ends_at) == ():
            continue
        demand[assignment_id][block.module_id] = (
            demand[assignment_id].get(block.module_id, 0) + credit_minutes
        )
    return unavailable, {key: dict(value) for key, value in demand.items()}


def _slot_periods(calendar: _CalendarData) -> dict[date, list[Period]]:
    """The periods of real grid slots: one building crosses each date with every weekday's."""
    return {
        day: [
            period
            for period in periods
            if (period.building_id, day.weekday(), period.start_local, period.end_local)
            in calendar.timeslots_by_signature
        ]
        for day, periods in calendar.periods_by_date.items()
    }


def _grid_building_for(
    building_id: int | None,
    home_building_id: int | None,
    building_grid: Mapping[int, int],
) -> int | None:
    """Building whose grid a class follows; mirrors ``grid_building_for_class_on``."""
    if building_id is None:
        return None
    if building_id in building_grid:
        return building_grid[building_id]
    if not building_grid:
        return building_id
    if home_building_id is None:
        return building_id
    return building_grid.get(home_building_id, home_building_id)


async def _stored_grid_buildings(
    db: AsyncSession, organization_id: int, rows: Sequence
) -> dict[int, int]:
    """Grid building of each stored lesson row, as the planner tagged its period.

    The room is the stored fact: a class or room that moved afterwards makes a
    future lesson invalid. A venue without its own grid follows the building of
    the class. Empty with one building, so its periods stay untagged (F3-I08).
    """
    buildings = await _load_buildings(db, organization_id)
    if len(buildings) <= 1:
        return {}
    building_grid = {building.id: building.id for building in buildings if building.has_own_grid}
    room_rows = await db.execute(
        select(models.Room.id, models.Room.building_id).where(
            models.Room.organization_id == organization_id
        )
    )
    room_buildings = dict(room_rows.all())
    class_rows = await db.execute(
        select(CurricularAssignment.id, models.Class.id, models.Class.building_id)
        .join(models.Class, models.Class.id == CurricularAssignment.class_id)
        .where(
            CurricularAssignment.organization_id == organization_id,
            CurricularAssignment.id.in_({row.assignment_id for row in rows}),
        )
    )
    classes = {
        assignment_id: (class_id, building_id)
        for assignment_id, class_id, building_id in class_rows.all()
    }
    # A joint lesson follows its first class, like ``period_in_building``.
    first_classes: dict[str, tuple[int, int]] = {}
    for row in rows:
        entry = classes[row.assignment_id]
        first_classes[row.stable_key] = min(first_classes.get(row.stable_key, entry), entry)
    return {
        row.id: _grid_building_for(
            room_buildings[row.room_id], first_classes[row.stable_key][1], building_grid
        )
        for row in rows
    }


def _apply_operational_demand(
    executed: Mapping[int, Mapping[int, int]],
    requirements: Mapping[int, tuple[ModuleRequirement, ...]],
    demand: Mapping[int, Mapping[int, int]],
) -> dict[int, dict[int, int]]:
    """Fold planned substitution minutes into the consumed demand.

    A module takes at most what it still needs. The rest goes on to the next ones,
    and then to any module with room: a plan can point at a module that is full by now
    or that left the class. It can never push the snapshot outside its required minutes.
    """
    result: dict[int, dict[int, int]] = {
        assignment_id: dict(modules) for assignment_id, modules in executed.items()
    }
    for assignment_id, modules in demand.items():
        required_modules = requirements.get(assignment_id)
        if not required_modules:
            continue
        ordered = sorted(required_modules, key=lambda row: (row.sequence, row.module_id))
        progress = result.get(assignment_id, {})
        left = sum(modules.values())
        waiting = 0
        for module in ordered:
            waiting += modules.get(module.module_id, 0)
            current = progress.get(module.module_id, 0)
            taken = min(waiting, max(0, module.required_minutes - current))
            if taken:
                progress = {**progress, module.module_id: current + taken}
                waiting -= taken
                left -= taken
        result[assignment_id] = progress_after(ordered, progress, left)
    return result


async def _load_grid_settings(
    db: AsyncSession, organization_id: int
) -> tuple[LunchRule | None, int, int, int]:
    """Read the lunch rule, travel minutes and role parameters, failing on a partial lunch rule.

    A school without a grid-settings row never configured a lunch window, so the
    rule is absent and travel keeps the school default. A row with some but not
    all lunch fields is an incomplete configuration and is reported instead of
    silently ignored.
    """
    settings = await db.scalar(
        select(models.OrganizationGridSettings).where(
            models.OrganizationGridSettings.organization_id == organization_id
        )
    )
    if settings is None:
        return (
            None,
            DEFAULT_TRAVEL_MINUTES,
            DEFAULT_ROLE_WEEKS_PER_YEAR,
            DEFAULT_ROLE_MARGIN_PERCENT,
        )
    travel_minutes = (
        DEFAULT_TRAVEL_MINUTES if settings.travel_minutes is None else settings.travel_minutes
    )
    role_weeks_per_year = settings.role_weeks_per_year
    role_margin_percent = settings.role_margin_percent
    values = (
        settings.lunch_window_start,
        settings.lunch_window_end,
        settings.lunch_min_duration_minutes,
    )
    if all(value is None for value in values):
        return None, travel_minutes, role_weeks_per_year, role_margin_percent
    if any(value is None for value in values):
        raise SnapshotConfigurationError(
            "LUNCH_CONFIGURATION_INCOMPLETE",
            "A configuração de almoço da escola está incompleta.",
        )
    try:
        return (
            LunchRule(values[0], values[1], values[2]),
            travel_minutes,
            role_weeks_per_year,
            role_margin_percent,
        )
    except ValueError as exc:
        raise SnapshotConfigurationError(
            "INVALID_LUNCH_RULE", "A configuração de almoço da escola é inválida."
        ) from exc


async def _load_inactive_teacher_ids(
    db: AsyncSession,
    organization_id: int,
    teacher_ids: Set[int],
) -> frozenset[int]:
    """Teachers of the assignments that are archived or lost the teaching capability (W01)."""
    if not teacher_ids:
        return frozenset()
    rows = (
        await db.execute(
            select(
                models.Teacher.id,
                models.OrganizationMembership.lifecycle_status,
                models.OrganizationMembership.can_teach,
            )
            .outerjoin(
                models.OrganizationMembership,
                and_(
                    models.OrganizationMembership.id == models.Teacher.organization_membership_id,
                    models.OrganizationMembership.organization_id == organization_id,
                ),
            )
            .where(
                models.Teacher.organization_id == organization_id,
                models.Teacher.id.in_(teacher_ids),
            )
        )
    ).all()
    return frozenset(
        teacher_id
        for teacher_id, lifecycle_status, can_teach in rows
        if lifecycle_status != models.MembershipLifecycleStatus.active or not can_teach
    )


async def _load_teacher_presence(
    db: AsyncSession,
    organization_id: int,
    teacher_ids: Set[int],
) -> tuple[TeacherPresenceRule, ...]:
    """Read the non-default presence rules of the assignment teachers.

    Uses the same filter as the readiness fingerprint (I05): an active member
    with teaching capability, present in the assignments. Only rules that differ
    from the default travel in the snapshot, ordered by teacher id (I04).
    """
    if not teacher_ids:
        return ()
    rows = (
        await db.execute(
            select(
                models.Teacher.id,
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
                models.Teacher.id.in_(teacher_ids),
                or_(
                    models.Teacher.lunch_required.is_(False),
                    models.Teacher.minimum_presence_hours.is_not(None),
                ),
            )
            .order_by(models.Teacher.id)
        )
    ).all()
    return tuple(
        TeacherPresenceRule(
            teacher_id=row.id,
            lunch_required=row.lunch_required,
            minimum_minutes=(
                None if row.minimum_presence_hours is None else row.minimum_presence_hours * 60
            ),
            max_gap_minutes=(
                None
                if row.maximum_presence_gap_hours is None
                else row.maximum_presence_gap_hours * 60
            ),
        )
        for row in rows
    )


async def stability_window(db: AsyncSession, organization_id: int) -> int:
    settings = await db.scalar(
        select(models.OrganizationSettings).where(
            models.OrganizationSettings.organization_id == organization_id
        )
    )
    if settings is None:
        return DEFAULT_REPAIR_WINDOW_DAYS
    configured = settings.repair_stability_window_days
    if configured is not None and configured < 0:
        raise SnapshotConfigurationError(
            "INVALID_STABILITY_WINDOW", "A janela de estabilidade é inválida."
        )
    return resolve_repair_window_days(settings)


def _stability_protected_dates(
    year: models.SchedulerSchoolYear,
    calendar: _CalendarData,
    school_today: date,
    window: int,
) -> frozenset[date]:
    dates = grid_dates(
        year.start_date,
        year.hard_end_date,
        {slot.day_of_week for slot in calendar.grid_slots},
    )
    return frozenset(protected_grid_dates(dates, school_today, window))


async def _load_buildings(
    db: AsyncSession, organization_id: int
) -> tuple[models.SchoolBuilding, ...]:
    rows = await db.scalars(
        select(models.SchoolBuilding)
        .where(models.SchoolBuilding.organization_id == organization_id)
        .order_by(models.SchoolBuilding.sort_order, models.SchoolBuilding.id)
    )
    return tuple(rows.all())


async def load_class_building_days(
    db: AsyncSession, organization_id: int
) -> tuple[ClassBuildingDayRule, ...]:
    rows = await db.scalars(
        select(models.ClassBuildingDay)
        .where(models.ClassBuildingDay.organization_id == organization_id)
        .order_by(
            models.ClassBuildingDay.class_id,
            models.ClassBuildingDay.weekday,
            models.ClassBuildingDay.building_id,
            models.ClassBuildingDay.valid_from.nullsfirst(),
            models.ClassBuildingDay.id,
        )
    )
    return tuple(
        ClassBuildingDayRule(
            row.class_id, row.weekday, row.building_id, row.valid_from, row.valid_until
        )
        for row in rows.all()
    )


async def _load_building_maps(
    db: AsyncSession,
    organization_id: int,
    class_ids: Set[int],
    legacy_buildings: bool,
) -> tuple[dict[int, int], dict[int, int]]:
    """Class and room building maps; empty for the legacy single-building shape."""
    if legacy_buildings:
        return {}, {}
    class_buildings: dict[int, int] = {}
    if class_ids:
        class_rows = await db.execute(
            select(models.Class.id, models.Class.building_id).where(
                models.Class.organization_id == organization_id,
                models.Class.id.in_(class_ids),
            )
        )
        class_buildings = {
            class_id: building_id
            for class_id, building_id in class_rows.all()
            if building_id is not None
        }
    room_rows = await db.execute(
        select(models.Room.id, models.Room.building_id).where(
            models.Room.organization_id == organization_id,
            models.Room.is_archived.is_(False),
        )
    )
    room_buildings = {
        room_id: building_id for room_id, building_id in room_rows.all() if building_id is not None
    }
    return class_buildings, room_buildings


async def load_shared_room_ids(db: AsyncSession, organization_id: int) -> frozenset[int]:
    """Rooms of the places outside the school, which activities may share (S20)."""
    buildings = await _load_buildings(db, organization_id)
    if len(buildings) <= 1:
        return frozenset()
    class_buildings = await db.scalars(
        select(models.Class.building_id).where(
            models.Class.organization_id == organization_id,
            models.Class.is_archived.is_(False),
        )
    )
    _, room_building = await _load_building_maps(db, organization_id, set(), False)
    day_rules = await load_class_building_days(db, organization_id)
    return shared_rooms(
        room_building,
        {row.id for row in buildings if row.has_own_grid},
        class_buildings.all(),
        (row.building_id for row in day_rules),
    )


def _without_shared_rooms(
    rows: Sequence[Unavailability], shared_room_ids: frozenset[int]
) -> list[Unavailability]:
    """Lessons never occupy a shared room, so they leave no unavailability on it."""
    return [
        row
        for row in rows
        if row.resource_type is not UnavailableResource.ROOM
        or row.resource_id not in shared_room_ids
    ]


async def _load_calendar(
    db: AsyncSession,
    organization_id: int,
    year: models.SchedulerSchoolYear,
    *,
    strategy: SchedulingStrategy,
    school_today: date,
    grid_version_id: int | None = None,
    has_authorized_classes: bool = False,
    buildings: Sequence[models.SchoolBuilding] = (),
    legacy_buildings: bool = True,
) -> _CalendarData:
    resolved = await _resolve_building_grids(
        db,
        organization_id,
        school_today=school_today,
        pinned_version_id=grid_version_id,
        buildings=buildings,
        legacy_buildings=legacy_buildings,
    )
    timeslots = [row for _building_id, blocks in resolved for row in blocks]
    if not timeslots:
        raise SnapshotConfigurationError(
            "GRID_NOT_CONFIGURED", "A grelha semanal da escola não está configurada."
        )
    for _building_id, blocks in resolved:
        _reject_overlapping_slots(blocks)
    slots = tuple(
        GridSlot(row.day_of_week, row.start_time, row.end_time, building_id)
        for building_id, blocks in resolved
        for row in blocks
    )
    blocked, class_blocked = await _load_blocked_dates(db, organization_id, year.start_date.year)
    limit = (
        year.hard_end_date
        if strategy is SchedulingStrategy.ADAPTIVE_RECOVERY or has_authorized_classes
        else year.preferred_end_date
    )
    if limit is None:
        raise SnapshotConfigurationError(
            "PREFERRED_END_DATE_NOT_CONFIGURED",
            "A data preferencial de conclusão do ano letivo não está definida.",
        )
    dates = grid_dates(year.start_date, limit, {slot.day_of_week for slot in slots})
    periods = [
        normalize_period(day, slot.start_local, slot.end_local, year.timezone, slot.building_id)
        for day in dates
        if day not in blocked
        for slot in slots
        if legacy_buildings or slot.day_of_week == day.weekday()
    ]
    by_signature: dict[tuple[int | None, int, time, time], list[Period]] = defaultdict(list)
    by_date: dict[date, list[Period]] = defaultdict(list)
    signature_by_timeslot: dict[int, tuple[int | None, int, time, time]] = {}
    timeslots_by_signature: dict[tuple[int | None, int, time, time], set[int]] = defaultdict(set)
    for building_id, blocks in resolved:
        for row in blocks:
            signature = (building_id, row.day_of_week, row.start_time, row.end_time)
            signature_by_timeslot[row.id] = signature
            timeslots_by_signature[signature].add(row.id)
    for period in periods:
        signature = (
            period.building_id,
            period.school_date.weekday(),
            period.start_local,
            period.end_local,
        )
        by_signature[signature].append(period)
        by_date[period.school_date].append(period)
    return _CalendarData(
        grid_slots=slots,
        periods=tuple(periods),
        blocked_dates=blocked,
        class_blocked_dates=class_blocked,
        periods_by_signature=MappingProxyType(
            {key: tuple(value) for key, value in by_signature.items()}
        ),
        periods_by_date=MappingProxyType({key: tuple(value) for key, value in by_date.items()}),
        signature_by_timeslot=MappingProxyType(signature_by_timeslot),
        timeslots_by_signature=MappingProxyType(
            {key: frozenset(value) for key, value in timeslots_by_signature.items()}
        ),
    )


async def _resolve_grid_blocks(
    db: AsyncSession,
    organization_id: int,
    *,
    school_today: date,
    pinned_version_id: int | None,
) -> list[models.Timeslot]:
    """Resolve the school's weekly blocks for readers outside the snapshot."""
    return await _legacy_grid_blocks(
        db, organization_id, school_today=school_today, pinned_version_id=pinned_version_id
    )


async def _resolve_building_grids(
    db: AsyncSession,
    organization_id: int,
    *,
    school_today: date,
    pinned_version_id: int | None,
    buildings: Sequence[models.SchoolBuilding],
    legacy_buildings: bool,
) -> list[tuple[int | None, list[models.Timeslot]]]:
    """Resolve the weekly blocks of each building with its own grid.

    A single-building school keeps the legacy shape: its resolved blocks are
    untagged so the snapshot digest does not change (F3-I08). With several
    buildings, each building with its own grid resolves the pinned pending
    version or the active version effective on the school date, falling back to
    the legacy unversioned blocks only for the first building.
    """
    if legacy_buildings:
        blocks = await _legacy_grid_blocks(
            db, organization_id, school_today=school_today, pinned_version_id=pinned_version_id
        )
        return [(None, blocks)]
    pinned_version = None
    if pinned_version_id is not None:
        pinned_version = await db.scalar(
            select(models.GridVersion).where(
                models.GridVersion.organization_id == organization_id,
                models.GridVersion.id == pinned_version_id,
            )
        )
        if pinned_version is None or pinned_version.state != models.GridVersionState.PENDING:
            raise SnapshotConfigurationError(
                "GRID_VERSION_CHANGED",
                "A proposta de alteração da grelha já não está pendente.",
            )
    first_building_id = buildings[0].id if buildings else None
    resolved: list[tuple[int | None, list[models.Timeslot]]] = []
    for building in buildings:
        if not building.has_own_grid:
            continue
        if pinned_version is not None and pinned_version.building_id == building.id:
            blocks = await _version_blocks(db, organization_id, pinned_version.id)
            if not blocks:
                raise SnapshotConfigurationError(
                    "GRID_VERSION_EMPTY", "A grelha proposta não tem períodos definidos."
                )
            resolved.append((building.id, blocks))
            continue
        versions = (
            await db.scalars(
                select(models.GridVersion)
                .where(
                    models.GridVersion.organization_id == organization_id,
                    models.GridVersion.building_id == building.id,
                )
                .order_by(models.GridVersion.effective_date, models.GridVersion.id)
            )
        ).all()
        references = [
            GridVersionRef(
                id=version.id,
                effective_date=version.effective_date,
                state=version.state.value,
            )
            for version in versions
        ]
        selected_id = select_effective_grid_version(references, school_today)
        blocks = (
            await _version_blocks(db, organization_id, selected_id)
            if selected_id is not None
            else []
        )
        if not blocks and building.id == first_building_id:
            blocks = await _unversioned_blocks(db, organization_id)
        resolved.append((building.id, blocks))
    return resolved


async def _legacy_grid_blocks(
    db: AsyncSession,
    organization_id: int,
    *,
    school_today: date,
    pinned_version_id: int | None,
) -> list[models.Timeslot]:
    """Resolve the weekly blocks of the legacy single-building school."""
    if pinned_version_id is not None:
        version = await db.scalar(
            select(models.GridVersion).where(
                models.GridVersion.organization_id == organization_id,
                models.GridVersion.id == pinned_version_id,
            )
        )
        if version is None or version.state != models.GridVersionState.PENDING:
            raise SnapshotConfigurationError(
                "GRID_VERSION_CHANGED",
                "A proposta de alteração da grelha já não está pendente.",
            )
        blocks = await _version_blocks(db, organization_id, version.id)
        if not blocks:
            raise SnapshotConfigurationError(
                "GRID_VERSION_EMPTY", "A grelha proposta não tem períodos definidos."
            )
        return blocks
    versions = (
        await db.scalars(
            select(models.GridVersion)
            .where(models.GridVersion.organization_id == organization_id)
            .order_by(models.GridVersion.effective_date, models.GridVersion.id)
        )
    ).all()
    references = [
        GridVersionRef(
            id=version.id,
            effective_date=version.effective_date,
            state=version.state.value,
        )
        for version in versions
    ]
    selected_id = select_effective_grid_version(references, school_today)
    if selected_id is not None:
        blocks = await _version_blocks(db, organization_id, selected_id)
        if blocks:
            return blocks
    return await _unversioned_blocks(db, organization_id)


async def _version_blocks(
    db: AsyncSession, organization_id: int, version_id: int
) -> list[models.Timeslot]:
    return list(
        (
            await db.scalars(
                select(models.Timeslot)
                .where(
                    models.Timeslot.organization_id == organization_id,
                    models.Timeslot.grid_version_id == version_id,
                )
                .order_by(models.Timeslot.day_of_week, models.Timeslot.start_time)
            )
        ).all()
    )


async def _unversioned_blocks(db: AsyncSession, organization_id: int) -> list[models.Timeslot]:
    return list(
        (
            await db.scalars(
                select(models.Timeslot)
                .where(
                    models.Timeslot.organization_id == organization_id,
                    models.Timeslot.grid_version_id.is_(None),
                )
                .order_by(models.Timeslot.day_of_week, models.Timeslot.start_time)
            )
        ).all()
    )


def _reject_overlapping_slots(timeslots: Sequence[models.Timeslot]) -> None:
    by_day: dict[int, list[tuple[time, time]]] = defaultdict(list)
    for row in timeslots:
        by_day[row.day_of_week].append((row.start_time, row.end_time))
    for weekday, intervals in by_day.items():
        ordered = sorted(intervals)
        for (_, first_end), (second_start, _) in zip(ordered, ordered[1:], strict=False):
            if second_start < first_end:
                raise SnapshotConfigurationError(
                    "OVERLAPPING_GRID_SLOTS",
                    f"A grelha de {weekday} tem períodos sobrepostos.",
                )


async def _load_blocked_dates(
    db: AsyncSession, organization_id: int, school_year_start_year: int
) -> tuple[frozenset[date], Mapping[int, frozenset[date]]]:
    """Split the events of the school year into school-wide blocks and per-class flow blocks."""
    events = (
        await db.scalars(
            select(models.SchoolCalendarEvent).where(
                models.SchoolCalendarEvent.organization_id == organization_id,
                models.SchoolCalendarEvent.applies_to_school_year(school_year_start_year),
            )
        )
    ).all()
    rows: list[dict] = []
    for event in events:
        if event.end_date < event.start_date:
            raise SnapshotConfigurationError(
                "INVALID_CALENDAR_EVENT",
                "Existe um evento de calendário com datas inválidas.",
            )
        rows.append(
            {
                "event_type": event.event_type,
                "start_date": event.start_date,
                "end_date": event.end_date,
                "class_ids": tuple(event.class_ids or ()),
            }
        )
    blocked: set[date] = set()
    flows: list[dict] = []
    for row in rows:
        if str(getattr(row["event_type"], "value", row["event_type"])) == (
            INTERNSHIP_FLOW_EVENT_TYPE
        ):
            flows.append(row)
        else:
            blocked.update(event_dates(row))
    flow_classes = sorted({class_id for row in flows for class_id in row["class_ids"]})
    by_class = blocked_dates_by_class(flows, flow_classes)
    return (
        frozenset(blocked),
        MappingProxyType(
            {class_id: frozenset(days) for class_id, days in by_class.items() if days}
        ),
    )


async def _load_assignments(
    db: AsyncSession,
    organization_id: int,
    school_year_id: int,
) -> tuple[
    list[CurricularAssignment],
    dict[int, tuple[ModuleRequirement, ...]],
    dict[int, dict[int, int]],
]:
    assignments = (
        await db.scalars(
            select(CurricularAssignment)
            .where(
                CurricularAssignment.organization_id == organization_id,
                CurricularAssignment.school_year_id == school_year_id,
            )
            .order_by(CurricularAssignment.id)
        )
    ).all()
    if not assignments:
        raise SnapshotConfigurationError(
            "NO_CURRICULAR_ASSIGNMENTS",
            "Não existem atribuições curriculares configuradas para o ano letivo.",
        )
    # An assignment without modules leaves the plan: its past lessons stay as history
    # and its future lessons are released (F1-W22).
    # Planning view: a retired module is closed at its executed minutes and
    # never receives new credit. The executed minutes cover only the modules
    # that remain in the planning order.
    planning, executed = await load_planning_requirements(
        db, organization_id, [row.id for row in assignments]
    )
    return list(assignments), planning, executed


def _assignment_ids_by_class_subject(
    assignments: Sequence[CurricularAssignment],
) -> dict[tuple[int, int], list[int]]:
    """Every assignment of a class subject: one per teacher that owns a module of it."""
    by_key: dict[tuple[int, int], list[int]] = defaultdict(list)
    for row in assignments:
        by_key[(row.class_id, row.subject_id)].append(row.id)
    return by_key


async def _load_joint_groups(
    db: AsyncSession,
    organization_id: int,
    assignment_ids_by_key: Mapping[tuple[int, int], Sequence[int]],
) -> tuple[JointGroupPlan, ...]:
    """Active joint groups over the current curricular projection (WBS 3.2.1)."""
    groups = (
        await db.execute(
            select(models.JointLessonGroup.id, models.JointLessonGroup.subject_id)
            .where(models.JointLessonGroup.organization_id == organization_id)
            .order_by(models.JointLessonGroup.id)
        )
    ).all()
    if not groups:
        return ()
    group_ids = [group_id for group_id, _subject_id in groups]
    member_rows = (
        await db.execute(
            select(
                models.joint_lesson_group_member.c.group_id,
                models.ClassSubjectLink.class_id,
                models.ClassSubjectLink.subject_id,
            )
            .join(
                models.ClassSubjectLink,
                (
                    models.ClassSubjectLink.organization_id
                    == models.joint_lesson_group_member.c.organization_id
                )
                & (
                    models.ClassSubjectLink.id
                    == models.joint_lesson_group_member.c.class_subject_link_id
                ),
            )
            .where(
                models.joint_lesson_group_member.c.organization_id == organization_id,
                models.joint_lesson_group_member.c.group_id.in_(group_ids),
            )
        )
    ).all()
    module_rows = (
        await db.execute(
            select(
                models.joint_lesson_group_module.c.group_id,
                models.joint_lesson_group_module.c.module_id,
            )
            .where(
                models.joint_lesson_group_module.c.organization_id == organization_id,
                models.joint_lesson_group_module.c.group_id.in_(group_ids),
            )
            .order_by(models.joint_lesson_group_module.c.module_id)
        )
    ).all()
    members: dict[int, list[int]] = defaultdict(list)
    classes: dict[int, set[int]] = defaultdict(set)
    for group_id, class_id, subject_id in member_rows:
        assignment_ids = assignment_ids_by_key.get((class_id, subject_id), ())
        members[group_id].extend(assignment_ids)
        if assignment_ids:
            classes[group_id].add(class_id)
    modules: dict[int, list[int]] = defaultdict(list)
    for group_id, module_id in module_rows:
        modules[group_id].append(module_id)
    plans: list[JointGroupPlan] = []
    for group_id, subject_id in groups:
        member_ids = tuple(sorted(set(members.get(group_id, ()))))
        joint_modules = tuple(modules.get(group_id, ()))
        if len(classes.get(group_id, ())) < 2 or not joint_modules:
            raise SnapshotConfigurationError(
                "JOINT_GROUP_INCOMPLETE",
                "Existem aulas conjuntas com menos de duas turmas ativas ou sem módulos. "
                "Edite ou desfaça a junção.",
            )
        plans.append(JointGroupPlan(group_id, subject_id, member_ids, joint_modules))
    return tuple(plans)


async def _retired_modules(
    db: AsyncSession, organization_id: int, assignment_ids: Set[int]
) -> dict[int, set[int]]:
    """Retired (``planned = false``) modules per assignment, for joint grouping only."""
    if not assignment_ids:
        return {}
    rows = (
        await db.execute(
            select(CurricularRequirement.assignment_id, CurricularRequirement.module_id).where(
                CurricularRequirement.organization_id == organization_id,
                CurricularRequirement.assignment_id.in_(assignment_ids),
                CurricularRequirement.planned.is_(False),
            )
        )
    ).all()
    retired: dict[int, set[int]] = defaultdict(set)
    for assignment_id, module_id in rows:
        retired[assignment_id].add(module_id)
    return retired


async def _load_published_unit_keys(
    db: AsyncSession,
    organization_id: int,
    school_year_id: int,
    active_version: SchedulerVersionV1 | None,
) -> frozenset[str]:
    if active_version is None:
        return frozenset()
    rows = (
        await db.scalars(
            select(SchedulerLessonV1.teaching_unit_key)
            .where(
                SchedulerLessonV1.organization_id == organization_id,
                SchedulerLessonV1.school_year_id == school_year_id,
                SchedulerLessonV1.version_id == active_version.id,
            )
            .distinct()
        )
    ).all()
    return frozenset(rows)


def _window_credit(loaded: _Baseline) -> dict[str, Mapping]:
    """Minutes of each unit in the stability window, and the debt that they recover."""
    unit_of = {row.lesson_id: row.assignment_id for row in loaded.protected}
    protected: Counter[int] = Counter()
    for row in loaded.protected:
        protected[row.assignment_id] += row.credit_minutes
    held: Counter[tuple[int, int]] = Counter()
    for row in loaded.reservations:
        if row.lesson_id in unit_of:
            held[row.claim_id, unit_of[row.lesson_id]] += row.minutes
    return {"protected": protected, "held": held}


def _groups_of_planned_members(
    groups: Sequence[JointGroupPlan], planned_ids: Set[int]
) -> tuple[JointGroupPlan, ...]:
    """Joint groups over the assignments that plan; a group left with one member is gone."""
    reduced: list[JointGroupPlan] = []
    for group in groups:
        members = tuple(member for member in group.member_assignment_ids if member in planned_ids)
        if len(members) >= 2:
            reduced.append(
                JointGroupPlan(group.group_id, group.subject_id, members, group.module_ids)
            )
    return tuple(reduced)


async def _build_assignments(
    db: AsyncSession,
    organization_id: int,
    assignments: Sequence[CurricularAssignment],
    requirements: Mapping[int, tuple[ModuleRequirement, ...]],
    executed: Mapping[int, Mapping[int, int]],
    groups: Sequence[JointGroupPlan],
    published_unit_keys: Set[str],
) -> tuple[
    tuple[Assignment, ...], TeachingUnitPlan, dict[int, dict[int, int]], tuple[HomeRoom, ...]
]:
    """Build one domain unit per ``build_teaching_units`` unit (WBS 3.2.1-3.2.2)."""
    class_rows = (
        await db.execute(
            select(
                models.Class.id,
                models.Class.size,
                models.Class.name,
                models.Class.home_room_id,
            ).where(
                models.Class.organization_id == organization_id,
                models.Class.id.in_({row.class_id for row in assignments}),
            )
        )
    ).all()
    class_sizes = {class_id: (size, name) for class_id, size, name, _home in class_rows}
    home_room_by_class = {
        class_id: home_room_id
        for class_id, _size, _name, home_room_id in class_rows
        if home_room_id is not None
    }
    subject_types = {
        subject_id: (room_type_id, room_type_name, name, is_normal)
        for subject_id, room_type_id, room_type_name, name, is_normal in (
            await db.execute(
                select(
                    models.Subject.id,
                    models.Subject.room_type_id,
                    models.SchoolRoomType.name,
                    models.Subject.name,
                    models.SchoolRoomType.is_normal,
                )
                .join(models.Subject.room_type)
                .where(
                    models.Subject.organization_id == organization_id,
                    models.Subject.id.in_({row.subject_id for row in assignments}),
                )
            )
        ).all()
    }
    rooms = [
        (room.id, room.room_type_id, room.capacity)
        for room in (
            await db.execute(
                select(models.Room)
                .where(
                    models.Room.organization_id == organization_id,
                    models.Room.is_archived.is_(False),
                )
                .order_by(models.Room.id)
            )
        )
        .scalars()
        .all()
    ]
    grouped_ids = {member for group in groups for member in group.member_assignment_ids}
    retired = await _retired_modules(db, organization_id, grouped_ids)
    joint_modules = {
        member: set(group.module_ids) for group in groups for member in group.member_assignment_ids
    }
    assignments_of = _assignment_ids_by_class_subject(assignments)
    plans: list[AssignmentPlan] = []
    for row in assignments:
        kept = requirements.get(row.id, ())
        if row.id in grouped_ids and retired.get(row.id):
            dropped = retired[row.id]
            kept = tuple(module for module in kept if module.module_id not in dropped)
        if not kept:
            # No module left to plan, for example a former teacher of the class: it leaves the plan.
            continue
        own_minutes = executed.get(row.id, {})
        given_minutes = dict(own_minutes)
        siblings = assignments_of[(row.class_id, row.subject_id)]
        for module in kept:
            if module.module_id not in joint_modules.get(row.id, ()):
                continue
            # A joint module counts what every teacher of the class gave and the full
            # hours, so the member classes compare with each other whoever owns the module.
            given = sum(executed.get(sibling, {}).get(module.module_id, 0) for sibling in siblings)
            given_minutes[module.module_id] = given
        kept = tuple(
            ModuleRequirement(
                module.module_id,
                module.sequence,
                module.required_minutes
                + given_minutes.get(module.module_id, 0)
                - own_minutes.get(module.module_id, 0),
            )
            for module in kept
        )
        kept_ids = {module.module_id for module in kept}
        plans.append(
            AssignmentPlan(
                assignment_id=row.id,
                class_id=row.class_id,
                subject_id=row.subject_id,
                teacher_id=row.teacher_id,
                student_count=class_sizes.get(row.class_id, (0, ""))[0],
                modules=kept,
                executed_minutes={
                    module_id: minutes
                    for module_id, minutes in given_minutes.items()
                    if module_id in kept_ids
                },
            )
        )
    groups = _groups_of_planned_members(groups, {plan.assignment_id for plan in plans})
    try:
        plan = build_teaching_units(plans, groups, set(published_unit_keys))
    except ValueError as exc:
        raise SnapshotConfigurationError(
            "JOINT_GROUP_INCOMPLETE",
            "Uma aula conjunta é inconsistente com os módulos marcados nas turmas.",
        ) from exc

    result: list[Assignment] = []
    room_issues: list[dict[str, object]] = []
    for unit in plan.units:
        subject = subject_types.get(unit.subject_id)
        if subject is None:
            raise SnapshotConfigurationError(
                "UNKNOWN_SUBJECT", "Uma atribuição curricular refere uma disciplina desconhecida."
            )
        required_type_id, required_type_name, subject_name, subject_is_normal = subject
        if any(class_id not in class_sizes for class_id in unit.class_ids):
            raise SnapshotConfigurationError(
                "UNKNOWN_CLASS", "Uma atribuição curricular refere uma turma desconhecida."
            )
        names = [class_sizes[class_id][1] for class_id in unit.class_ids]
        required_capacity = sum(class_sizes[class_id][0] for class_id in unit.class_ids)
        eligibility = assess_room_eligibility(
            rooms,
            required_room_type=required_type_id,
            required_capacity=required_capacity,
            home_room_ids=[
                home_room_by_class[class_id]
                for class_id in unit.class_ids
                if class_id in home_room_by_class
            ],
            subject_is_normal=subject_is_normal,
        )
        if eligibility.reason is not None:
            issue: dict[str, object] = {
                "class_id": unit.class_ids[0],
                "class_name": ", ".join(name for name in names if name),
                "subject_id": unit.subject_id,
                "subject_name": subject_name,
                "required_room_type_name": required_type_name,
                "required_capacity": required_capacity,
                "max_available_capacity": eligibility.max_available_capacity,
                "reason": eligibility.reason.value,
            }
            if len(unit.class_ids) > 1:
                issue["class_ids"] = list(unit.class_ids)
            room_issues.append(issue)
            continue
        result.append(
            Assignment(
                assignment_id=unit.unit_id,
                class_ids=unit.class_ids,
                subject_id=unit.subject_id,
                teacher_id=unit.teacher_id,
                eligible_room_ids=eligibility.eligible_room_ids,
                modules=unit.modules,
                needs_special_room=not subject_is_normal,
            )
        )
    if room_issues:
        raise SnapshotConfigurationError(
            "NO_ELIGIBLE_ROOM",
            "Existem disciplinas sem sala compatível com o tipo e a lotação das turmas.",
            public_context={"room_issues": room_issues},
        )
    unit_executed = {unit.unit_id: dict(unit.executed_minutes) for unit in plan.units}
    return (
        tuple(result),
        plan,
        unit_executed,
        _valid_home_rooms(home_room_by_class, class_sizes, rooms),
    )


async def _load_room_facts(
    db: AsyncSession, organization_id: int, assignments: Sequence[Assignment]
) -> dict[str, object]:
    """Room capacities and computers, room courses, class courses and subject flags (W21, W22)."""
    class_ids = {class_id for row in assignments for class_id in row.class_ids}
    subject_ids = {row.subject_id for row in assignments}
    class_rows = (
        await db.execute(
            select(models.Class.id, models.Class.size, models.Class.course_id).where(
                models.Class.organization_id == organization_id,
                models.Class.id.in_(class_ids),
            )
        )
    ).all()
    subject_rows = (
        await db.execute(
            select(
                models.Subject.id,
                models.Subject.is_technological,
                models.Subject.requires_computers,
            ).where(
                models.Subject.organization_id == organization_id,
                models.Subject.id.in_(subject_ids),
            )
        )
    ).all()
    room_rows = (
        await db.execute(
            select(models.Room.id, models.Room.capacity, models.Room.computers).where(
                models.Room.organization_id == organization_id
            )
        )
    ).all()
    link_rows = (
        await db.execute(
            select(models.RoomCourse.room_id, models.RoomCourse.course_id).where(
                models.RoomCourse.organization_id == organization_id
            )
        )
    ).all()
    courses_by_room: dict[int, set[int]] = defaultdict(set)
    for room_id, course_id in link_rows:
        courses_by_room[room_id].add(course_id)
    return {
        "class_sizes": {row.id: row.size for row in class_rows},
        "class_courses": {row.id: row.course_id for row in class_rows},
        "technological_subjects": frozenset(row.id for row in subject_rows if row.is_technological),
        "computer_subjects": frozenset(row.id for row in subject_rows if row.requires_computers),
        "room_capacities": {row.id: row.capacity for row in room_rows},
        "room_computers": {row.id: row.computers for row in room_rows},
        "room_courses": {
            room_id: frozenset(course_ids) for room_id, course_ids in courses_by_room.items()
        },
    }


@steady
async def load_block_shapes(
    db: AsyncSession, organization_id: int, assignments: Sequence[RuleAssignment]
) -> tuple[AssignmentShape, ...]:
    """The assignments whose subject has a block or concentration rule (Phase 4)."""
    subject = models.Subject
    values = {
        row.id: row
        for row in (
            await db.execute(
                select(
                    subject.id,
                    subject.name,
                    subject.block_min,
                    subject.block_max,
                    subject.block_day_max,
                    subject.block_single_shift,
                    subject.is_concentrated,
                ).where(
                    subject.organization_id == organization_id,
                    subject.id.in_({row.subject_id for row in assignments}),
                )
            )
        ).all()
    }
    shapes = (
        AssignmentShape(
            row.assignment_id,
            values[row.subject_id].block_min,
            values[row.subject_id].block_max,
            values[row.subject_id].block_day_max,
            bool(values[row.subject_id].block_single_shift),
            bool(values[row.subject_id].is_concentrated),
            values[row.subject_id].name,
        )
        for row in assignments
        if row.subject_id in values
    )
    return tuple(row for row in shapes if row.limits is not None or row.concentrated)


def _valid_home_rooms(
    home_room_by_class: Mapping[int, int],
    class_sizes: Mapping[int, tuple[int, str]],
    rooms: Sequence[tuple[int, int | None, int]],
) -> tuple[HomeRoom, ...]:
    """Home rooms that are active and seat their class (D13); the others are ignored."""
    capacity_by_room = {room_id: capacity for room_id, _type_id, capacity in rooms}
    return tuple(
        HomeRoom(class_id=class_id, room_id=room_id)
        for class_id, room_id in sorted(home_room_by_class.items())
        if class_id in class_sizes and capacity_by_room.get(room_id, 0) >= class_sizes[class_id][0]
    )


# Heavier marks win when two timeslots of one signature disagree.
_MARK_WEIGHT = {
    AvailabilityMark.AULAS: 0,
    AvailabilityMark.ADICIONAIS: 1,
    AvailabilityMark.CARGOS: 2,
}


class _LoadedUnavailability(NamedTuple):
    hard: tuple[Unavailability, ...]
    soft: tuple[Unavailability, ...]
    roles: tuple[Unavailability, ...]  # Cargos periods; also present in ``soft``
    teacher_lunch_blocks: tuple[Unavailability, ...]
    teacher_lunch_days: frozenset[tuple[int, date]]
    teacher_roles: tuple[TeacherRole, ...] = ()
    protected_role_slots: tuple[ProtectedRoleSlot, ...] = ()
    teacher_meetings: tuple[TeacherMeeting, ...] = ()


async def _load_unavailability(
    db: AsyncSession,
    organization_id: int,
    *,
    calendar: _CalendarData,
    lunch_rule: LunchRule | None,
    timezone_name: str,
    teacher_ids: frozenset[int],
    class_ids: frozenset[int],
    meeting_start: date | None = None,
    meeting_end: date | None = None,
    swapped_days: SwappedDays | None = None,
) -> _LoadedUnavailability:
    """Marks and own lunches as unavailability, for the planned resources only."""
    teachers = (
        await db.execute(
            select(
                models.Teacher.id,
                models.Teacher.availability_submitted,
                models.Teacher.availability_alternation_start,
            ).where(models.Teacher.organization_id == organization_id)
        )
    ).all()
    alternation_starts = {row.id: row.availability_alternation_start for row in teachers}
    submitted_teachers = {
        row.id: row.availability_alternation_start
        for row in teachers
        if row.availability_submitted and row.id in teacher_ids
    }
    submitted_classes = {
        class_id: None
        for class_id in await db.scalars(
            select(models.Class.id).where(
                models.Class.organization_id == organization_id,
                models.Class.availability_submitted.is_(True),
                models.Class.is_archived.is_(False),
                models.Class.id.in_(list(class_ids)),
            )
        )
    }
    availability_rows = (
        await db.execute(
            select(
                models.Availability.teacher_id,
                models.Availability.timeslot_id,
                models.Availability.score,
                models.Availability.week,
            ).where(models.Availability.organization_id == organization_id)
        )
    ).all()
    class_rows = (
        await db.execute(
            select(
                models.ClassAvailability.class_id,
                models.ClassAvailability.timeslot_id,
                models.ClassAvailability.score,
            ).where(
                models.ClassAvailability.organization_id == organization_id,
                models.ClassAvailability.class_id.in_(list(submitted_classes)),
            )
        )
    ).all()
    lunch_preferences = (
        await db.execute(
            select(
                models.TeacherLunchPreference.teacher_id,
                models.TeacherLunchPreference.weekday,
                models.TeacherLunchPreference.week,
                models.TeacherLunchPreference.start_time,
            ).where(models.TeacherLunchPreference.organization_id == organization_id)
        )
    ).all()
    teacher_hard, teacher_soft, teacher_roles = _preference_unavailability(
        UnavailableResource.TEACHER,
        ((row.teacher_id, row.timeslot_id, row.score, row.week) for row in availability_rows),
        calendar,
        submitted=submitted_teachers,
        swapped_days=swapped_days or {},
    )
    class_hard, class_soft, class_roles = _preference_unavailability(
        UnavailableResource.CLASS,
        ((row.class_id, row.timeslot_id, row.score, 1) for row in class_rows),
        calendar,
        submitted=submitted_classes,
    )
    lunch_blocks, teacher_lunch_days = teacher_lunch_blocks(
        (
            (row.teacher_id, row.weekday, row.week, row.start_time)
            for row in lunch_preferences
            if row.teacher_id in teacher_ids
        ),
        alternation_starts,
        calendar.periods_by_date,
        lunch_rule,
        timezone_name,
    )
    hard: list[Unavailability] = [*teacher_hard, *class_hard, *lunch_blocks]
    soft: list[Unavailability] = [*teacher_soft, *class_soft]
    (
        role_rows,
        role_slots,
        meetings,
        role_forbidden,
    ) = await _load_roles_and_meetings(
        db,
        organization_id,
        teacher_ids=teacher_ids,
        alternation_starts=alternation_starts,
        calendar=calendar,
        meeting_start=meeting_start,
        meeting_end=meeting_end,
    )
    hard.extend(role_forbidden)
    return _LoadedUnavailability(
        tuple(hard),
        tuple(soft),
        (*teacher_roles, *class_roles),
        lunch_blocks,
        teacher_lunch_days,
        role_rows,
        role_slots,
        meetings,
    )


async def _load_roles_and_meetings(
    db: AsyncSession,
    organization_id: int,
    *,
    teacher_ids: Set[int],
    alternation_starts: Mapping[int, date | None],
    calendar: _CalendarData,
    meeting_start: date | None = None,
    meeting_end: date | None = None,
) -> tuple[
    tuple[TeacherRole, ...],
    tuple[ProtectedRoleSlot, ...],
    tuple[TeacherMeeting, ...],
    tuple[Unavailability, ...],
]:
    """Roles, protected slots and meetings of the assignment teachers as hard facts (W22)."""
    if not teacher_ids:
        return (), (), (), ()
    role_rows = (
        await db.scalars(
            select(models.TeacherRole)
            .where(
                models.TeacherRole.organization_id == organization_id,
                models.TeacherRole.teacher_id.in_(teacher_ids),
            )
            .order_by(models.TeacherRole.id)
        )
    ).all()
    roles = tuple(
        TeacherRole(
            teacher_id=row.teacher_id,
            role_type_id=row.role_type_id,
            annual_minutes=row.annual_minutes,
            protected=row.protected,
        )
        for row in role_rows
    )
    slot_rows = (
        (
            await db.execute(
                select(
                    models.TeacherRole.teacher_id,
                    models.TeacherRoleSlot.week,
                    models.Timeslot.day_of_week,
                    models.Timeslot.start_time,
                    models.Timeslot.end_time,
                )
                .join(
                    models.TeacherRole,
                    and_(
                        models.TeacherRole.organization_id == organization_id,
                        models.TeacherRole.id == models.TeacherRoleSlot.teacher_role_id,
                    ),
                )
                .join(
                    models.Timeslot,
                    and_(
                        models.Timeslot.organization_id == organization_id,
                        models.Timeslot.id == models.TeacherRoleSlot.timeslot_id,
                    ),
                )
                .where(
                    models.TeacherRoleSlot.organization_id == organization_id,
                    models.TeacherRoleSlot.teacher_role_id.in_([row.id for row in role_rows]),
                    models.TeacherRole.protected.is_(True),
                )
                .order_by(models.TeacherRoleSlot.id)
            )
        ).all()
        if role_rows
        else []
    )
    try:
        slots = tuple(
            ProtectedRoleSlot(
                teacher_id=teacher_id,
                weekday=weekday,
                start_local=start_time,
                end_local=end_time,
                week=week,
                alternation_start=alternation_starts.get(teacher_id),
            )
            for teacher_id, week, weekday, start_time, end_time in slot_rows
        )
    except ValueError as exc:
        raise SnapshotConfigurationError(
            "INVALID_ROLE_SLOT", "A configuração de cargos protegidos é inválida."
        ) from exc
    meeting_query = select(models.SchoolMeeting).where(
        models.SchoolMeeting.organization_id == organization_id
    )
    if meeting_start is not None:
        meeting_query = meeting_query.where(models.SchoolMeeting.date >= meeting_start)
    if meeting_end is not None:
        meeting_query = meeting_query.where(models.SchoolMeeting.date <= meeting_end)
    meeting_rows = (
        await db.scalars(
            meeting_query.order_by(
                models.SchoolMeeting.date,
                models.SchoolMeeting.start_time,
                models.SchoolMeeting.id,
            )
        )
    ).all()
    listed_by_meeting: dict[int, set[int]] = defaultdict(set)
    if meeting_rows:
        attendee_rows = (
            await db.execute(
                select(
                    models.SchoolMeetingTeacher.meeting_id,
                    models.SchoolMeetingTeacher.teacher_id,
                ).where(
                    models.SchoolMeetingTeacher.organization_id == organization_id,
                    models.SchoolMeetingTeacher.meeting_id.in_([row.id for row in meeting_rows]),
                )
            )
        ).all()
        for meeting_id, teacher_id in attendee_rows:
            listed_by_meeting[meeting_id].add(teacher_id)
    sorted_teacher_ids = sorted(teacher_ids)
    meeting_blocks: list[TeacherMeeting] = []
    for meeting in meeting_rows:
        listed = listed_by_meeting.get(meeting.id, set())
        if meeting.participant_mode == "ALL":
            participants = sorted_teacher_ids
        elif meeting.participant_mode == "LISTED":
            participants = [teacher_id for teacher_id in sorted_teacher_ids if teacher_id in listed]
        elif meeting.participant_mode == "ALL_EXCEPT":
            participants = [
                teacher_id for teacher_id in sorted_teacher_ids if teacher_id not in listed
            ]
        else:
            raise SnapshotConfigurationError(
                "INVALID_MEETING", "Existe uma reunião com um modo de participantes inválido."
            )
        for teacher_id in participants:
            try:
                meeting_blocks.append(
                    TeacherMeeting(
                        teacher_id=teacher_id,
                        school_date=meeting.date,
                        start_local=meeting.start_time,
                        end_local=meeting.end_time,
                        role_type_id=meeting.role_type_id,
                    )
                )
            except ValueError as exc:
                raise SnapshotConfigurationError(
                    "INVALID_MEETING", "A configuração de reuniões é inválida."
                ) from exc
    meetings = tuple(
        sorted(
            meeting_blocks,
            key=lambda row: (
                row.teacher_id,
                row.school_date,
                row.start_local,
                row.end_local,
                row.role_type_id or 0,
            ),
        )
    )
    busy: dict[Unavailability, None] = {}
    for slot in slots:
        for school_date, day_periods in sorted(calendar.periods_by_date.items()):
            if slot.applies_on(school_date):
                busy.update(
                    dict.fromkeys(
                        _teacher_busy(
                            slot.teacher_id, filter(slot.overlaps, day_periods), origin="role"
                        )
                    )
                )
    for meeting in meetings:
        day_periods = calendar.periods_by_date.get(meeting.school_date, ())
        busy.update(
            dict.fromkeys(
                _teacher_busy(
                    meeting.teacher_id, filter(meeting.overlaps, day_periods), origin="meeting"
                )
            )
        )
    return roles, slots, meetings, tuple(busy)


def _teacher_busy(
    teacher_id: int, periods: Iterable[Period], *, origin: str | None = None
) -> tuple[Unavailability, ...]:
    """Physical teacher facts, one per time even when several building grids share it."""
    return tuple(
        dict.fromkeys(
            Unavailability.physical(UnavailableResource.TEACHER, teacher_id, period, origin=origin)
            for period in periods
        )
    )


def _preference_unavailability(
    resource_type: UnavailableResource,
    scores: Iterable[tuple[int, int, int, int]],
    calendar: _CalendarData,
    *,
    submitted: Mapping[int, date | None],
    swapped_days: SwappedDays = MappingProxyType({}),
) -> tuple[list[Unavailability], list[Unavailability], list[Unavailability]]:
    """School availability marks become hard and soft unavailability (W06, W07).

    ``scores`` holds ``(resource_id, timeslot_id, score, week)``. ``submitted`` maps
    each resource that delivered its availability to its alternation start (None
    for no alternation). In a submitted resource a period without a row in the week
    of its date is blank, hence hard; Adicionais and Cargos are always soft; Aulas
    weighs nothing (Aulas is the preferred coverage). A resource that did not submit
    is free at every hour.
    """
    weighs: dict[tuple[int, int], dict[tuple, AvailabilityMark]] = defaultdict(dict)
    for resource_id, timeslot_id, score, week in scores:
        signature = calendar.signature_by_timeslot.get(timeslot_id)
        mark = mark_at(resource_id in submitted, score)
        if signature is None or mark is AvailabilityMark.FREE:
            continue
        cells = weighs[(resource_id, week)]
        cells[signature] = max(cells.get(signature, mark), mark, key=_MARK_WEIGHT.__getitem__)
    hard: list[Unavailability] = []
    soft: list[Unavailability] = []
    roles: list[Unavailability] = []
    for resource_id, alternation_start in sorted(submitted.items()):
        for period in calendar.periods:
            # A swapped day reads the marks of its source date, weekday and week.
            day = swapped_days.get(
                (resource_id, period.school_date, period.building_id),
                swapped_days.get((resource_id, period.school_date, None), period.school_date),
            )
            week = alternation_week(day, alternation_start)
            signature = (
                period.building_id,
                day.weekday(),
                period.start_local,
                period.end_local,
            )
            weighing = weighs.get((resource_id, week), {}).get(signature)
            if weighing is None:
                hard.append(
                    Unavailability(resource_type, resource_id, period, origin=resource_type.value)
                )
            elif weighing is not AvailabilityMark.AULAS:
                soft.append(
                    Unavailability(resource_type, resource_id, period, origin=resource_type.value)
                )
                if weighing is AvailabilityMark.CARGOS:
                    roles.append(
                        Unavailability(
                            resource_type, resource_id, period, origin=resource_type.value
                        )
                    )
    return hard, soft, roles


@dataclass(frozen=True)
class _LessonFilter:
    """The lessons of some dates, and every lesson of some assignments and rooms."""

    dates: frozenset[date]
    assignment_ids: frozenset[int]
    room_ids: frozenset[int]

    def condition(self, in_version: Sequence) -> ColumnElement[bool]:
        # The rows of a joint lesson share the key: all of them, or none.
        siblings = select(SchedulerLessonV1.stable_key).where(
            *in_version, SchedulerLessonV1.assignment_id.in_(self.assignment_ids)
        )
        return or_(
            SchedulerLessonV1.school_date.in_(self.dates),
            SchedulerLessonV1.stable_key.in_(siblings),
            SchedulerLessonV1.room_id.in_(self.room_ids),
        )


def _calendar_within(calendar: _CalendarData, dates: Set[date]) -> _CalendarData:
    return replace(
        calendar,
        periods=tuple(row for row in calendar.periods if row.school_date in dates),
        periods_by_signature=MappingProxyType(
            {
                key: tuple(row for row in rows if row.school_date in dates)
                for key, rows in calendar.periods_by_signature.items()
            }
        ),
        periods_by_date=MappingProxyType(
            {day: rows for day, rows in calendar.periods_by_date.items() if day in dates}
        ),
    )


def _assignments_in_order(
    scope: SnapshotScope, plan: PlanningSnapshot, unit_accounting: Mapping[int, tuple[int, ...]]
) -> frozenset[int]:
    """The assignments of the scope, and of the units that come before or after them."""
    units = {
        row.assignment_id
        for row in plan.assignments
        if scope.class_ids.intersection(row.class_ids)
        or scope.assignment_ids.intersection(unit_accounting[row.assignment_id])
    }
    tied = {
        unit_id
        for pair in (*plan.precedences, *concentration_pairs(plan))
        if units.intersection(pair)
        for unit_id in pair
    }
    return frozenset(payer for unit_id in units | tied for payer in unit_accounting[unit_id])


class _Baseline(NamedTuple):
    """What the published version gives to a snapshot."""

    baseline: tuple[ScheduledLesson, ...] = ()
    protected: tuple[ScheduledLesson, ...] = ()
    reservations: tuple[RecoveryAllocation, ...] = ()
    db_id_by_identity: Mapping[int, int] = MappingProxyType({})
    history_unavailable: tuple[Unavailability, ...] = ()
    # logical lesson -> class -> database row
    classes: Mapping[int, Mapping[int, int]] = MappingProxyType({})
    uncredited_count: int = 0
    relocated_from: Mapping[int, ScheduledLesson] = MappingProxyType({})
    swap_gaps: tuple[SwapGap, ...] = ()
    school_rules: SchoolRuleSet | None = None
    shared_room_ids: frozenset[int] = frozenset()
    outside_plan: tuple[Occupied, ...] = ()
    # The lessons found to have no hours left, when the caller has to read again.
    beyond_plan: frozenset[int] = frozenset()
    extra_ids: frozenset[int] = frozenset()
    extra: tuple[ScheduledLesson, ...] = ()
    # Published lessons that change (W07): the active lessons, causes and names.
    published_lessons: tuple[ScheduledLesson, ...] = ()
    published_release_reasons: Mapping[int, str] = MappingProxyType({})
    published_classes: Mapping[int, tuple[int, ...]] = MappingProxyType({})
    published_subjects: Mapping[int, int | None] = MappingProxyType({})


async def _load_baseline(
    db: AsyncSession,
    organization_id: int,
    school_year_id: int,
    zone: ZoneInfo,
    *,
    active_version: SchedulerVersionV1 | None,
    now_utc: datetime,
    protected_dates: frozenset[date],
    assignments: Mapping[int, Assignment] | None = None,
    executed: Mapping[int, Mapping[int, int]] | None = None,
    hand_set: HandSetHours,
    extra_ids: frozenset[int] = frozenset(),
    unit_keys: Mapping[str, int] | None = None,
    class_ids_by_unit: Mapping[int, tuple[int, ...]] | None = None,
    accounting_classes: Mapping[int, int] | None = None,
    units: Mapping[int, Assignment] | None = None,
    unit_accounting: Mapping[int, tuple[int, ...]] = MappingProxyType({}),
    calendar: _CalendarData,
    unavailable: tuple[Unavailability, ...],
    operational_unavailable: Sequence[Unavailability],
    shared_among: Callable[[Iterable[ScheduledLesson]], frozenset[int]],
    school_rules: SchoolRuleSet | None,
    draft: Callable[..., PlanningSnapshot] | None = None,
    swaps: tuple[DaySwap, ...] = (),
    rule_unavailable: Sequence[Unavailability] = (),
    published_groups: Sequence[GroupLesson] = (),
    only: _LessonFilter | None = None,
    published_until: date | None = None,
    accounting_subjects: Mapping[int, int] | None = None,
) -> _Baseline:
    """The published lessons, split into history and what a generation may still plan.

    With ``only``, the lessons stay as they are published, even where a rule now
    forbids them.
    """
    shared_room_ids = shared_among(())
    if active_version is None:
        return _Baseline(school_rules=school_rules, shared_room_ids=shared_room_ids)
    version_lessons = await load_version_lessons(
        db,
        organization_id,
        school_year_id,
        active_version,
        zone,
        unit_keys=unit_keys,
        class_ids_by_unit=class_ids_by_unit,
        accounting_classes=accounting_classes,
        units=units,
        only=only,
    )
    identity_by_db_id = version_lessons.identity_by_db_id
    unresolved = version_lessons.unresolved_identities
    published_reasons: dict[int, str] | None = {} if published_until is not None else None
    unit_subjects = {unit_id: unit.subject_id for unit_id, unit in (units or {}).items()}
    published_classes: dict[int, tuple[int, ...]] = {}
    published_subjects: dict[int, int | None] = {}
    for lesson in version_lessons.lessons:
        classes = lesson.class_ids
        if classes is None:
            classes = tuple(
                sorted(version_lessons.db_ids_by_identity_class.get(lesson.lesson_id, ()))
            )
        published_classes[lesson.lesson_id] = tuple(classes)
        published_subjects[lesson.lesson_id] = (
            unit_subjects[lesson.assignment_id]
            if lesson.assignment_id in unit_subjects
            else (accounting_subjects or {}).get(lesson.assignment_id)
        )
    if published_reasons is not None and unresolved:
        owners_by_pair = _unit_of_class_module(units or {})
        for lesson in version_lessons.lessons:
            if lesson.lesson_id not in unresolved:
                continue
            classes = published_classes.get(lesson.lesson_id, ())
            modules = sorted({piece.module_id for piece in lesson.slices})
            owned = [
                owners_by_pair.get((class_id, module_id))
                for class_id in classes
                for module_id in modules
            ]
            owners = [unit_id for unit_id in owned if unit_id is not None]
            published_reasons[lesson.lesson_id] = unresolved_lesson_cause(
                owner_units=owners,
                total_pairs=len(classes) * len(modules),
                owned_pairs=len(owners),
            )
    # Only a lesson that already started keeps the teacher recorded on it. A later
    # lesson of a former teacher keeps its slot and passes to the current teacher of
    # its unit, unless that teacher has another lesson then (it is released).
    baseline = hand_over_future_lessons(
        [lesson for lesson in version_lessons.lessons if lesson.lesson_id not in unresolved],
        {unit_id: unit.teacher_id for unit_id, unit in (units or {}).items()},
        now_utc=now_utc,
        causes=published_reasons,
    )
    # No unit plans an unresolved lesson. It still counts as history when it started,
    # and as history without credit (one warning) when nobody logged it.
    retired = tuple(lesson for lesson in version_lessons.lessons if lesson.lesson_id in unresolved)
    if only is None:
        await _reject_unlinked_joint_lessons(
            db,
            organization_id,
            school_year_id,
            active_version,
            version_lessons,
            now_utc=now_utc,
            protected_dates=protected_dates,
        )
    history_unavailable: list[Unavailability] = []
    uncredited_count = 0
    relocated_from: dict[int, ScheduledLesson] = {}
    opened_gaps: tuple[SwapGap, ...] = ()
    given: list[tuple[int, tuple[int, ...], date, int]] = []
    if assignments is not None and executed is not None:
        history, baseline, uncredited_count = await _split_version_history(
            db,
            organization_id,
            school_year_id,
            active_version,
            (*baseline, *retired),
            assignments,
            executed,
            hand_set,
            now_utc=now_utc,
            retired_ids=unresolved,
            extra_ids=extra_ids,
        )
        limits = school_rules.teacher_limits if school_rules else ()
        hours = school_rules.class_hours if school_rules else None
        capped = hours is not None and hours.max_week_minutes is not None
        untaught = await _load_untaught_classes(db, organization_id, school_year_id, active_version)
        today = now_utc.astimezone(zone).date()
        taught_today: list[tuple[int, date, int, int]] = []
        absent_days: set[tuple[int, date]] = set()
        still_taught = [(row.teacher_id, row.period) for row in published_groups]
        # A subject with a new teacher hands its future lessons over, but not an old absence.
        recorded = {row.lesson_id: row.teacher_id for row in version_lessons.lessons}
        # History is copied into the proposal after search. Its future physical
        # intervals must remain unavailable even though it earns no planned credit.
        for lesson in history:
            if lesson.lesson_id in unresolved:
                # No unit plans it any more: its classes come from its own rows.
                class_ids = tuple(version_lessons.db_ids_by_identity_class[lesson.lesson_id])
                teacher_id = lesson.teacher_id
            else:
                assignment = assignments[lesson.assignment_id]
                class_ids = assignment.class_ids
                teacher_id = lesson.teacher_id or assignment.teacher_id
            key = str(lesson.lesson_id)
            taught = tuple(row for row in class_ids if (key, row) not in untaught)
            if taught:
                day = lesson.period.school_date
                if day >= today and lesson.lesson_id not in unresolved:
                    start, end = local_interval(lesson.period)
                    taught_today.append((lesson.assignment_id, day, start, end))
                given.append((teacher_id, taught, day, lesson.period.duration_minutes))
                still_taught.append((teacher_id, lesson.period))
            else:
                absent_id = recorded[lesson.lesson_id] or teacher_id
                absent_days.add((absent_id, lesson.period.school_date))
            if lesson.period.end_utc <= now_utc:
                continue
            for resource_type, resource_id in (
                *((UnavailableResource.CLASS, class_id) for class_id in class_ids),
                (UnavailableResource.TEACHER, teacher_id),
                (UnavailableResource.ROOM, lesson.room_id),
            ):
                if resource_id is not None:
                    history_unavailable.append(
                        Unavailability.physical(resource_type, resource_id, lesson.period)
                    )
        shared_room_ids = shared_among(baseline)
        history_unavailable = _without_shared_rooms(history_unavailable, shared_room_ids)
        unavailable = (
            *unavailable,
            *_without_shared_rooms(operational_unavailable, shared_room_ids),
        )
        substituted = []
        if limits or capped or swaps or (school_rules and school_rules.block_rules):
            substituted = await _load_substitute_lessons(db, organization_id, school_year_id)
        for teacher_id, class_ids, day, minutes, start, taught_on in substituted:
            given.append((teacher_id, class_ids, day, minutes))
            if day >= today:
                taught_today += [
                    (unit_id, day, start, start + minutes)
                    for unit_id, payers in unit_accounting.items()
                    if taught_on.intersection(payers)
                ]
        if limits:
            school_rules = replace(school_rules, teacher_limits=remaining_limits(limits, given))
        if capped:
            this_week = iso_week_of(today)
            school_rules = replace(
                school_rules,
                class_hours=replace(hours, given=_class_week_minutes(given, since=this_week)),
            )
        if school_rules and school_rules.block_rules and taught_today:
            blocks = replace(school_rules.block_rules, given=tuple(taught_today))
            school_rules = replace(school_rules, block_rules=blocks)
        keep = partial(
            _without_released_lessons,
            assignments=assignments,
            now_utc=now_utc,
            protected_dates=protected_dates,
            calendar=calendar,
            unavailable=unavailable,
            school_rules=school_rules,
        )
        keep_for_changes = partial(keep, reasons=published_reasons)
        evicted: frozenset[int] = frozenset()
        if swaps:
            # Before the release: the lessons of the old date move instead of leaving.
            planned = draft(
                unavailable=(*unavailable, *history_unavailable),
                school_rules=school_rules,
                shared_room_ids=shared_room_ids,
            )
            staying = keep(baseline)
            hours = _hours_outside_plan(history, version_lessons, untaught, substituted)
            published = baseline
            moves = relocate_swapped_lessons(
                planned,
                published,
                staying,
                swaps,
                calendar.periods,
                published_groups,
                hours,
            )
            relocated_from = {row.lesson_id: row for row in published if row.lesson_id in moves}
            if published_reasons is not None:
                for lesson_id in relocated_from:
                    published_reasons[lesson_id] = DAY_SWAP
            baseline = tuple(moves.get(row.lesson_id, row) for row in published)
            evicted = _evicted_by_swaps(
                published, staying, keep, unavailable, rule_unavailable, swaps
            )
            opened_gaps = swap_gaps(
                planned,
                published,
                staying,
                keep(baseline),
                swaps,
                calendar.periods,
                published_groups,
                hours,
                evicted=evicted,
            )
        if only is None:
            baseline = keep_for_changes(baseline)
            # Lessons evicted solely by a swap's weekday marks must keep DAY_SWAP.
            if published_reasons is not None:
                for lesson_id in evicted:
                    published_reasons[lesson_id] = DAY_SWAP
            # ponytail: a lesson that a day swap moves here still refuses the generation.
            beyond_plan = _lessons_beyond_plan(
                [row for row in baseline if row.lesson_id not in relocated_from],
                assignments,
                executed,
                now_utc=now_utc,
                protected_dates=protected_dates,
            )
            if beyond_plan:
                return _Baseline(beyond_plan=beyond_plan, extra_ids=extra_ids)
            baseline = _reproject_baseline(
                baseline,
                assignments,
                executed,
                now_utc=now_utc,
                protected_dates=protected_dates,
                reasons=published_reasons,
            )
            # After the swaps: the direction may bring lessons to a day with an absence.
            still_taught += [
                (row.teacher_id or assignments[row.assignment_id].teacher_id, row.period)
                for row in baseline
            ]
            # Past days too: the clock must not change the digest.
            history_unavailable = [
                *history_unavailable,
                *_hours_of_absent_days(absent_days, still_taught, calendar),
            ]
        else:
            # A lesson of a module that changed since waits for the next generation.
            baseline = tuple(
                row for row in baseline if _modules_hold(row, assignments[row.assignment_id])
            )
    protected = [
        lesson
        for lesson in baseline
        if lesson.period.start_utc <= now_utc
        or (only is None and lesson.period.school_date in protected_dates)
    ]
    if only is not None:
        # The published modules of a past lesson are not in order after an absence. The
        # baseline keeps them; only the facts of the plan follow the progress.
        protected = _reproject_baseline(
            protected,
            assignments or {},
            executed or {},
            now_utc=now_utc,
            protected_dates=protected_dates,
        )
    reservations = (
        await db.scalars(
            select(SchedulerRecoveryReservationV1)
            .where(
                SchedulerRecoveryReservationV1.organization_id == organization_id,
                SchedulerRecoveryReservationV1.school_year_id == school_year_id,
                SchedulerRecoveryReservationV1.version_id == active_version.id,
            )
            .order_by(SchedulerRecoveryReservationV1.id)
        )
    ).all()
    allocations = tuple(
        RecoveryAllocation(
            row.version_id,
            identity_by_db_id[row.lesson_id],
            row.debt_id,
            row.minutes,
        )
        for row in reservations
        # Without a filter, a reservation of an unknown lesson is an error.
        if only is None or row.lesson_id in identity_by_db_id
    )
    return _Baseline(
        baseline=tuple(baseline),
        protected=tuple(protected),
        reservations=allocations,
        db_id_by_identity=MappingProxyType(
            {identity: db_id for db_id, identity in identity_by_db_id.items()}
        ),
        history_unavailable=tuple(history_unavailable),
        classes=version_lessons.db_ids_by_identity_class,
        uncredited_count=uncredited_count,
        relocated_from=MappingProxyType(relocated_from),
        swap_gaps=opened_gaps,
        school_rules=school_rules,
        shared_room_ids=shared_room_ids,
        extra_ids=extra_ids,
        extra=tuple(row for row in version_lessons.lessons if row.lesson_id in extra_ids),
        outside_plan=(
            () if only is None else _outside_plan(version_lessons, baseline, assignments or {})
        ),
        published_lessons=(version_lessons.lessons if published_until is not None else ()),
        published_release_reasons=MappingProxyType(dict(published_reasons or {})),
        published_classes=MappingProxyType(published_classes),
        published_subjects=MappingProxyType(published_subjects),
    )


def _hours_of_absent_days(
    absent_days: Set[tuple[int, date]],
    still_taught: Iterable[tuple[int, Period]],
    calendar: _CalendarData,
) -> list[Unavailability]:
    """The free hours of a day with an absence: no lesson of another day goes there.

    The teacher may be away for the whole day, and nobody would report the new lesson. The
    lessons that the teacher still gives that day keep their hours.
    """
    kept: dict[tuple[int, date], list[Period]] = defaultdict(list)
    for teacher_id, period in still_taught:
        kept[(teacher_id, period.school_date)].append(period)
    return [
        Unavailability.physical(UnavailableResource.TEACHER, teacher_id, period)
        for teacher_id, day in sorted(absent_days)
        for period in calendar.periods_by_date.get(day, ())
        if not any(
            period.start_utc < row.end_utc and row.start_utc < period.end_utc
            for row in kept[(teacher_id, day)]
        )
    ]


def _modules_hold(lesson: ScheduledLesson, assignment: Assignment) -> bool:
    required = {row.module_id: row.required_minutes for row in assignment.modules}
    return all(
        row.offset_minutes + row.credit_minutes <= required.get(row.module_id, 0)
        for row in lesson.slices
    )


def _outside_plan(
    version_lessons: VersionLessons,
    baseline: Sequence[ScheduledLesson],
    assignments: Mapping[int, Assignment],
) -> tuple[Occupied, ...]:
    """The published lessons with a record, or that no unit plans any more: they stay there."""
    planned = {row.lesson_id for row in baseline}
    return tuple(
        Occupied(
            row.lesson_id,
            row.period,
            row.teacher_id or assignments[row.assignment_id].teacher_id,
            row.room_id,
            tuple(sorted(version_lessons.db_ids_by_identity_class.get(row.lesson_id, ()))),
        )
        for row in version_lessons.lessons
        if row.lesson_id not in planned
    )


def _evicted_by_swaps(
    published: Sequence[ScheduledLesson],
    staying: Sequence[ScheduledLesson],
    keep: Callable[..., tuple[ScheduledLesson, ...]],
    unavailable: Sequence[Unavailability],
    rule_unavailable: Sequence[Unavailability],
    swaps: Sequence[DaySwap],
) -> frozenset[int]:
    """The lessons of a new date that only the marks of the old weekday take away."""
    swapped = {(swap.teacher_id, swap.target) for swap in swaps}
    rules = set(rule_unavailable)
    without_marks = tuple(
        row
        for row in unavailable
        if row.resource_type is not UnavailableResource.TEACHER
        or (row.resource_id, row.period.school_date) not in swapped
        or row in rules
    )
    return frozenset(row.lesson_id for row in keep(published, unavailable=without_marks)) - {
        row.lesson_id for row in staying
    }


def _hours_outside_plan(
    history: Sequence[ScheduledLesson],
    version_lessons: VersionLessons,
    untaught: Set[tuple[str, int]],
    substituted: Sequence[tuple[int, tuple[int, ...], date, int, int, frozenset[int]]],
) -> dict[tuple[int, date], list[Period]]:
    """The hours that each class has besides the plan: lessons given, logged or substituted."""
    filled = {
        (class_id, day, start)
        for _, classes, day, _, start, _ in substituted
        for class_id in classes
    }
    hours: dict[tuple[int, date], list[Period]] = defaultdict(list)
    for lesson in history:
        day = lesson.period.school_date
        start, _ = local_interval(lesson.period)
        for class_id in version_lessons.db_ids_by_identity_class.get(lesson.lesson_id, ()):
            if (str(lesson.lesson_id), class_id) not in untaught or (
                class_id,
                day,
                start,
            ) in filled:
                hours[(class_id, day)].append(lesson.period)
    return hours


def _is_protected(lesson: ScheduledLesson, now_utc: datetime, protected_dates: Set[date]) -> bool:
    return lesson.period.start_utc <= now_utc or lesson.period.school_date in protected_dates


async def _reject_unlinked_joint_lessons(
    db: AsyncSession,
    organization_id: int,
    school_year_id: int,
    version: SchedulerVersionV1,
    version_lessons: VersionLessons,
    *,
    now_utc: datetime,
    protected_dates: Set[date],
) -> None:
    """A protected joint lesson no unit plans any more, and nobody logged, blocks the update.

    Logged history never does: it stays as history (F1-W23).
    """
    unlinked = [
        lesson
        for lesson in version_lessons.lessons
        if lesson.lesson_id in version_lessons.unresolved_identities
        and len(version_lessons.db_ids_by_identity_class.get(lesson.lesson_id, ())) > 1
        and _is_protected(lesson, now_utc, protected_dates)
    ]
    if not unlinked:
        return
    logged = await _logged_stable_keys(db, organization_id, school_year_id, version)
    if any(str(lesson.lesson_id) not in logged for lesson in unlinked):
        raise SnapshotConfigurationError(
            "JOINT_PUBLISHED_LESSONS_CONFLICT",
            "Uma aula conjunta publicada usa uma unidade que já não existe. Gere um novo horário.",
        )


async def _logged_stable_keys(
    db: AsyncSession,
    organization_id: int,
    school_year_id: int,
    version: SchedulerVersionV1,
) -> set[str]:
    """Stable keys of the lessons with a completed or occurrence log."""
    return set(
        (
            await db.scalars(
                select(SchedulerLessonV1.stable_key)
                .join(
                    SchedulerLessonLogV1,
                    or_(
                        SchedulerLessonLogV1.lesson_id == SchedulerLessonV1.id,
                        SchedulerLessonLogV1.lesson_id == SchedulerLessonV1.source_lesson_id,
                    ),
                )
                .where(
                    SchedulerLessonV1.organization_id == organization_id,
                    SchedulerLessonV1.school_year_id == school_year_id,
                    SchedulerLessonV1.version_id == version.id,
                    SchedulerLessonLogV1.organization_id == organization_id,
                    SchedulerLessonLogV1.school_year_id == school_year_id,
                    SchedulerLessonLogV1.status.in_(("COMPLETED", "OCCURRENCE")),
                )
            )
        ).all()
    )


async def split_version_history(
    db: AsyncSession,
    organization_id: int,
    school_year_id: int,
    version: SchedulerVersionV1,
    lessons: Sequence[ScheduledLesson],
    assignments: Mapping[int, Assignment],
    executed: Mapping[int, Mapping[int, int]],
    hand_set: HandSetHours,
    *,
    now_utc: datetime,
    retired_ids: Set[int] = frozenset(),
    extra_ids: Set[int] = frozenset(),
) -> tuple[tuple[ScheduledLesson, ...], tuple[ScheduledLesson, ...]]:
    """Separate logged history, including missed lessons, from planned credit.

    Candidate history still points to the previous version's operational log.
    Completed lessons are history even when another earlier lesson was missed.
    """
    history, rest, _ = await _split_version_history(
        db,
        organization_id,
        school_year_id,
        version,
        lessons,
        assignments,
        executed,
        hand_set,
        now_utc=now_utc,
        retired_ids=retired_ids,
        extra_ids=extra_ids,
    )
    return history, rest


async def _split_version_history(
    db: AsyncSession,
    organization_id: int,
    school_year_id: int,
    version: SchedulerVersionV1,
    lessons: Sequence[ScheduledLesson],
    assignments: Mapping[int, Assignment],
    executed: Mapping[int, Mapping[int, int]],
    hand_set: HandSetHours,
    *,
    now_utc: datetime,
    retired_ids: Set[int],
    extra_ids: Set[int],
) -> tuple[tuple[ScheduledLesson, ...], tuple[ScheduledLesson, ...], int]:
    """``(history, plannable, uncredited)``: the third value counts lessons kept without credit.

    A retired lesson belongs to no unit (its assignment left the plan). Logged,
    it is history; unlogged and past, it is history without credit; unlogged and
    ahead, it is released. A past unlogged lesson beyond the room left in its
    curriculum is history without credit as well (F1-W22), and so is a lesson of the
    protected days with no hours left for it (``extra_ids``).
    """
    logged = await _logged_stable_keys(db, organization_id, school_year_id, version)
    retired = tuple(row for row in lessons if row.lesson_id in retired_ids)
    planned = tuple(row for row in lessons if row.lesson_id not in retired_ids)
    history = tuple(row for row in planned if str(row.lesson_id) in logged)
    unlogged = tuple(row for row in planned if str(row.lesson_id) not in logged)
    past = tuple(row for row in unlogged if row.period.start_utc <= now_utc)
    ahead = tuple(row for row in unlogged if row.period.start_utc > now_utc)
    extra = tuple(row for row in ahead if row.lesson_id in extra_ids)
    future = tuple(row for row in ahead if row.lesson_id not in extra_ids)
    consumed, protected = split_consumed_lessons(past, assignments, executed, hand_set)
    protected, uncredited = split_uncredited_lessons(protected, assignments, executed)
    retired_history = tuple(
        row for row in retired if str(row.lesson_id) in logged or row.period.start_utc <= now_utc
    )
    without_credit = (
        *uncredited,
        *(row for row in retired_history if str(row.lesson_id) not in logged),
    )
    # Hours set by hand change future demand. A hypothetical future lesson
    # covered by those minutes was never operational history.
    return (
        (*history, *consumed, *uncredited, *extra, *retired_history),
        (*protected, *future),
        len(without_credit),
    )


def _without_released_lessons(
    lessons: Sequence[ScheduledLesson],
    assignments: Mapping[int, Assignment],
    *,
    now_utc: datetime,
    protected_dates: frozenset[date],
    calendar: _CalendarData,
    unavailable: tuple[Unavailability, ...],
    school_rules: SchoolRuleSet | None,
    reasons: dict[int, str] | None = None,
) -> tuple[ScheduledLesson, ...]:
    """Drop the future lessons the configuration rules out, even inside the window.

    The window forbids new lessons, not removals. With ``reasons``, records the W07
    cause of each dropped lesson.
    """
    window_unavailable = tuple(
        row for row in unavailable if row.period.school_date in protected_dates
    )
    kept: list[ScheduledLesson] = []
    for lesson in lessons:
        reason = release_reason_from_window(
            lesson,
            assignments[lesson.assignment_id],
            now_utc=now_utc,
            protected_dates=protected_dates,
            blocked_dates=calendar.blocked_dates,
            class_blocked_dates=calendar.class_blocked_dates,
            unavailable=window_unavailable,
            school_rules=school_rules,
        )
        if reason is None:
            kept.append(lesson)
        elif reasons is not None:
            reasons[lesson.lesson_id] = reason
    return tuple(kept)


def _curriculum_changed(lessons: Sequence[ScheduledLesson], assignment: Assignment) -> bool:
    """Whether a lesson was planned for a module that left the selection or got shorter."""
    planning = {module.module_id: module.required_minutes for module in assignment.modules}
    return any(
        slice_.module_id not in planning
        or slice_.offset_minutes + slice_.credit_minutes > planning[slice_.module_id]
        for row in lessons
        for slice_ in row.slices
    )


def _lessons_beyond_plan(
    lessons: Sequence[ScheduledLesson],
    assignments: Mapping[int, Assignment],
    executed: Mapping[int, Mapping[int, int]],
    *,
    now_utc: datetime,
    protected_dates: frozenset[date],
) -> frozenset[int]:
    """Lessons of the protected days that find no hours left in their subject.

    A substitution planned or given with the last hours of a subject leaves its published
    lessons without any. They stay in the timetable and count no hours, oldest first.
    """
    by_assignment: dict[int, list[ScheduledLesson]] = defaultdict(list)
    for lesson in lessons:
        by_assignment[lesson.assignment_id].append(lesson)
    beyond: set[int] = set()
    for identity, rows in by_assignment.items():
        assignment = assignments[identity]
        room = sum(module.required_minutes for module in assignment.modules) - sum(
            executed.get(identity, {}).values()
        )
        changed = _curriculum_changed(rows, assignment)
        for row in sorted(
            rows, key=lambda row: (row.period.school_date, row.period.start_utc, row.lesson_id)
        ):
            started = row.period.start_utc <= now_utc
            if not started and (changed or row.period.school_date not in protected_dates):
                continue
            if not started and row.credit_minutes > room:
                beyond.add(row.lesson_id)
                continue
            room -= row.credit_minutes
    return frozenset(beyond)


async def _extra_lessons(
    db: AsyncSession,
    organization_id: int,
    lessons: Sequence[ScheduledLesson],
    units: Sequence[Assignment],
) -> tuple[ScheduleException, ...]:
    """One line for each class of each lesson that stays with no hours left for it."""
    if not lessons:
        return ()
    by_id = {unit.assignment_id: unit for unit in units}
    names = dict(
        (
            await db.execute(
                select(models.Subject.id, models.Subject.name).where(
                    models.Subject.organization_id == organization_id,
                    models.Subject.id.in_({by_id[row.assignment_id].subject_id for row in lessons}),
                )
            )
        ).all()
    )
    return tuple(
        ScheduleException(
            "EXTRA_LESSON",
            class_id,
            row.period.school_date,
            row.credit_minutes,
            names.get(by_id[row.assignment_id].subject_id),
        )
        for row in sorted(lessons, key=lambda row: (row.period.start_utc, row.lesson_id))
        for class_id in by_id[row.assignment_id].class_ids
    )


async def _deferred_published_debt(
    db: AsyncSession,
    organization_id: int,
    snapshot: PlanningSnapshot,
    deferred: Mapping[tuple[int, int], int],
) -> tuple[dict[str, object], ...]:
    """The W22 list with class and subject names and the sentence the school reads."""
    if not deferred:
        return ()
    units = {row.assignment_id: row for row in snapshot.assignments}
    class_ids = {class_id for _unit_id, class_id in deferred}
    subject_ids = {units[unit_id].subject_id for unit_id, _class_id in deferred if unit_id in units}
    class_names = (
        dict(
            (
                await db.execute(
                    select(models.Class.id, models.Class.name).where(
                        models.Class.organization_id == organization_id,
                        models.Class.id.in_(class_ids),
                    )
                )
            ).all()
        )
        if class_ids
        else {}
    )
    subject_names = (
        dict(
            (
                await db.execute(
                    select(models.Subject.id, models.Subject.name).where(
                        models.Subject.organization_id == organization_id,
                        models.Subject.id.in_(subject_ids),
                    )
                )
            ).all()
        )
        if subject_ids
        else {}
    )
    rows = []
    for (unit_id, class_id), minutes in sorted(deferred.items()):
        unit = units.get(unit_id)
        subject_id = unit.subject_id if unit is not None else None
        rows.append(
            {
                "class_id": class_id,
                "class_name": class_names.get(class_id),
                "subject_id": subject_id,
                "subject_name": subject_names.get(subject_id),
                "minutes": minutes,
                "message": DEFERRED_DEBT_MESSAGE,
            }
        )
    return tuple(rows)


def _reproject_baseline(
    lessons: Sequence[ScheduledLesson],
    assignments: Mapping[int, Assignment],
    executed: Mapping[int, Mapping[int, int]],
    *,
    now_utc: datetime,
    protected_dates: frozenset[date],
    reasons: dict[int, str] | None = None,
) -> tuple[ScheduledLesson, ...]:
    """Reproject movable lessons onto the current planning modules.

    A retired or shortened module shrinks the residual demand. Past lessons are
    never removed. Future lessons inside the stability window are removed only
    when this assignment's curriculum changed (a slice references a module that
    left the selection, or its required minutes no longer hold); an unchanged
    assignment keeps its full stability. Genuinely movable excess outside the
    window is always released. When the fixed credit alone cannot fit, the
    snapshot fails explicitly instead of deleting a protected position.
    """
    by_assignment: dict[int, list[ScheduledLesson]] = defaultdict(list)
    for lesson in lessons:
        by_assignment[lesson.assignment_id].append(lesson)
    revised: dict[int, ScheduledLesson] = {}
    dropped: set[int] = set()
    for identity, rows in by_assignment.items():
        assignment = assignments[identity]
        completed = executed.get(identity, {})
        residual = sum(module.required_minutes for module in assignment.modules) - sum(
            completed.values()
        )
        ordered = sorted(
            rows, key=lambda row: (row.period.school_date, row.period.start_utc, row.lesson_id)
        )
        changed = _curriculum_changed(ordered, assignment)
        releasable = [
            row
            for row in ordered
            if row.period.start_utc > now_utc
            and (changed or not is_physically_protected(row.period, now_utc, protected_dates))
        ]
        releasable_ids = {row.lesson_id for row in releasable}
        fixed_credit = sum(
            row.credit_minutes for row in ordered if row.lesson_id not in releasable_ids
        )
        if fixed_credit > residual:
            raise SnapshotConfigurationError(
                "PROTECTED_LESSON_EXCEEDS_CURRICULUM",
                "Existem aulas passadas ou dentro da janela de estabilidade "
                "que não cabem no currículo selecionado.",
            )
        fitted = [row for row in ordered if row.lesson_id not in releasable_ids]
        credit = fixed_credit
        for row in releasable:
            if credit + row.credit_minutes > residual:
                dropped.add(row.lesson_id)
                if reasons is not None:
                    reasons[row.lesson_id] = MODULE_RETIRED_OR_SHORTENED
                continue
            fitted.append(row)
            credit += row.credit_minutes
        if not fitted:
            continue
        fitted.sort(key=lambda row: (row.period.school_date, row.period.start_utc, row.lesson_id))
        slices = project_module_slices(
            assignment.modules,
            completed_minutes=completed,
            lessons=tuple(
                FutureLesson(
                    row.lesson_id,
                    row.period.school_date,
                    row.period.start_local.hour * 60 + row.period.start_local.minute,
                    row.period.duration_minutes,
                    row.credit_minutes,
                )
                for row in fitted
            ),
            require_complete=False,
        )
        by_lesson: dict[int, list[ModuleSlice]] = defaultdict(list)
        for slice_ in slices:
            by_lesson[slice_.lesson_id].append(slice_)
        for row in fitted:
            revised[row.lesson_id] = replace(row, slices=tuple(by_lesson[row.lesson_id]))
    return tuple(revised.get(row.lesson_id, row) for row in lessons if row.lesson_id not in dropped)


@dataclass(frozen=True)
class VersionLessons:
    """One version's lessons as domain values, with sibling-aware identity maps."""

    lessons: tuple[ScheduledLesson, ...]
    identity_by_db_id: Mapping[int, int]
    db_id_by_identity: Mapping[int, int]
    db_ids_by_identity_class: Mapping[int, Mapping[int, int]]
    unresolved_identities: frozenset[int]


def _sibling_rows_are_consistent(first: Row, group: Sequence[Row]) -> bool:
    physical = (
        first.teaching_unit_key,
        first.school_date,
        first.starts_at,
        first.ends_at,
        first.room_id,
        first.physical_minutes,
        first.credit_minutes,
    )
    for other in group[1:]:
        if (
            other.teaching_unit_key,
            other.school_date,
            other.starts_at,
            other.ends_at,
            other.room_id,
            other.physical_minutes,
            other.credit_minutes,
        ) != physical:
            return False
    return True


async def load_version_lessons(
    db: AsyncSession,
    organization_id: int,
    school_year_id: int,
    version: SchedulerVersionV1,
    zone: ZoneInfo,
    *,
    unit_keys: Mapping[str, int] | None = None,
    class_ids_by_unit: Mapping[int, tuple[int, ...]] | None = None,
    accounting_classes: Mapping[int, int] | None = None,
    units: Mapping[int, Assignment] | None = None,
    only: _LessonFilter | None = None,
) -> VersionLessons:
    """Lessons of one version grouped into logical lessons (WBS 3.2.3).

    Sister rows of a joint lesson share ``stable_key``; they collapse into one
    domain ``ScheduledLesson`` carrying every member class and the unit id
    resolved from ``teaching_unit_key``. Physical metadata, slices and the unit
    key must match across sisters (``JOINT_LESSON_INCONSISTENT``).

    A key that no longer names a unit is linked to the unit that now holds the
    classes and modules of the lesson (F1-W23, needs ``units``). A lesson no unit
    holds is ``unresolved``: it keeps its own assignment and never joins the plan.
    A lesson whose recorded teacher is not the unit's teacher carries that
    teacher (F1-W06); a lesson of the unit's own teacher carries none.
    ``only`` limits the lessons that are read.
    """
    in_version = (
        SchedulerLessonV1.organization_id == organization_id,
        SchedulerLessonV1.version_id == version.id,
    )
    wanted = () if only is None else (only.condition(in_version),)
    rows = (
        await db.execute(
            select(
                SchedulerLessonV1.id,
                SchedulerLessonV1.assignment_id,
                SchedulerLessonV1.teacher_id,
                SchedulerLessonV1.stable_key,
                SchedulerLessonV1.school_date,
                SchedulerLessonV1.starts_at,
                SchedulerLessonV1.ends_at,
                SchedulerLessonV1.room_id,
                SchedulerLessonV1.physical_minutes,
                SchedulerLessonV1.credit_minutes,
                SchedulerLessonV1.source_lesson_id,
                SchedulerLessonV1.teaching_unit_key,
            )
            .where(
                SchedulerLessonV1.organization_id == organization_id,
                SchedulerLessonV1.school_year_id == school_year_id,
                SchedulerLessonV1.version_id == version.id,
                SchedulerLessonV1.id.not_in(
                    select(SchedulerLessonLogV1.lesson_id).where(
                        SchedulerLessonLogV1.organization_id == organization_id,
                        SchedulerLessonLogV1.withdrawn_at.is_not(None),
                    )
                ),
                *wanted,
            )
            .order_by(SchedulerLessonV1.id)
        )
    ).all()
    if not rows:
        empty: Mapping = MappingProxyType({})
        return VersionLessons((), empty, empty, empty, frozenset())
    grid_buildings = await _stored_grid_buildings(db, organization_id, rows)
    row_identity = {row.id: _identity(row.stable_key) for row in rows}
    slice_rows = (
        await db.execute(
            select(
                SchedulerLessonSliceV1.lesson_id,
                SchedulerLessonSliceV1.module_id,
                SchedulerLessonSliceV1.offset_minutes,
                SchedulerLessonSliceV1.minutes,
            )
            .where(
                SchedulerLessonSliceV1.organization_id == organization_id,
                SchedulerLessonSliceV1.school_year_id == school_year_id,
                # A subquery, not the id list: a school year exceeds the 32 767 bind limit.
                SchedulerLessonSliceV1.lesson_id.in_(
                    select(SchedulerLessonV1.id).where(*in_version, *wanted)
                ),
            )
            .order_by(SchedulerLessonSliceV1.id)
        )
    ).all()
    slices_by_db_id: dict[int, list[tuple[int, int, int]]] = defaultdict(list)
    for slice_row in slice_rows:
        slices_by_db_id[slice_row.lesson_id].append(
            (slice_row.module_id, slice_row.offset_minutes, slice_row.minutes)
        )

    known_unit_keys = dict(unit_keys or {})
    unit_class_ids = dict(class_ids_by_unit or {})
    accounting_class = dict(accounting_classes or {})
    unit_of_class_module = _unit_of_class_module(units or {})
    groups: dict[str, list[Row]] = defaultdict(list)
    for row in rows:
        groups[row.stable_key].append(row)

    lessons: list[ScheduledLesson] = []
    identity_by_db_id: dict[int, int] = {}
    db_id_by_identity: dict[int, int] = {}
    db_ids_by_identity_class: dict[int, dict[int, int]] = {}
    unresolved: set[int] = set()
    for stable_key, group in sorted(
        groups.items(), key=lambda pair: min(row.id for row in pair[1])
    ):
        identity = _identity(stable_key)
        first = group[0]
        if not _sibling_rows_are_consistent(first, group):
            raise SnapshotConfigurationError(
                "JOINT_LESSON_INCONSISTENT",
                "As aulas irmãs de uma aula conjunta não são idênticas. Gere um novo horário.",
            )
        base_slices = sorted(slices_by_db_id.get(first.id, ()))
        if any(sorted(slices_by_db_id.get(row.id, ())) != base_slices for row in group[1:]):
            raise SnapshotConfigurationError(
                "JOINT_LESSON_INCONSISTENT",
                "As aulas irmãs de uma aula conjunta não partilham os mesmos módulos.",
            )
        key_unit = known_unit_keys.get(first.teaching_unit_key)
        unit_id = _unit_of_lesson(
            key_unit,
            {accounting_class.get(row.assignment_id) for row in group},
            {module_id for module_id, _, _ in base_slices},
            unit_of_class_module,
            units or {},
        )
        if unit_id is not None and unit_id != key_unit:
            unit_class_ids[unit_id] = units[unit_id].class_ids
        expected_classes = unit_class_ids.get(unit_id) if unit_id is not None else None
        class_ids: tuple[int, ...] | None = None
        if expected_classes is not None:
            row_classes = {accounting_class.get(row.assignment_id) for row in group}
            if None in row_classes or set(row_classes) != set(expected_classes):
                raise SnapshotConfigurationError(
                    "JOINT_LESSON_INCONSISTENT",
                    "Uma aula conjunta publicada não tem exatamente as aulas irmãs das suas turmas.",
                )
            class_ids = tuple(expected_classes)
        else:
            unresolved.add(identity)
        local_start = first.starts_at.astimezone(zone)
        local_end = first.ends_at.astimezone(zone)
        lessons.append(
            ScheduledLesson(
                lesson_id=identity,
                assignment_id=unit_id if unit_id is not None else first.assignment_id,
                period=normalize_period(
                    first.school_date,
                    time(local_start.hour, local_start.minute),
                    time(local_end.hour, local_end.minute),
                    zone.key,
                    building_id=grid_buildings.get(first.id),
                ),
                room_id=first.room_id,
                credit_minutes=first.credit_minutes,
                slices=tuple(
                    ModuleSlice(identity, module_id, offset, credit)
                    for module_id, offset, credit in sorted(base_slices)
                ),
                source_lesson_id=(
                    row_identity.get(first.source_lesson_id)
                    if first.source_lesson_id is not None
                    else None
                ),
                class_ids=class_ids,
                teacher_id=_recorded_teacher(
                    first.teacher_id, unit_id, units, unresolved, identity
                ),
            )
        )
        for row in group:
            identity_by_db_id[row.id] = identity
            class_id = accounting_class.get(row.assignment_id)
            if class_id is not None:
                db_ids_by_identity_class.setdefault(identity, {})[class_id] = row.id
        db_id_by_identity[identity] = min(row.id for row in group)
    return VersionLessons(
        tuple(lessons),
        MappingProxyType(identity_by_db_id),
        MappingProxyType(db_id_by_identity),
        MappingProxyType(
            {
                identity: MappingProxyType(rows)
                for identity, rows in db_ids_by_identity_class.items()
            }
        ),
        frozenset(unresolved),
    )


def _unit_of_class_module(units: Mapping[int, Assignment]) -> dict[tuple[int, int], int]:
    """The unit that plans each (class, module); a pair two units claim is left out."""
    owners: dict[tuple[int, int], int | None] = {}
    for unit_id, unit in units.items():
        for class_id in unit.class_ids:
            for module in unit.modules:
                pair = (class_id, module.module_id)
                owners[pair] = unit_id if pair not in owners else None
    return {pair: unit_id for pair, unit_id in owners.items() if unit_id is not None}


def _unit_of_lesson(
    key_unit: int | None,
    class_ids: set[int | None],
    module_ids: set[int],
    unit_of_class_module: Mapping[tuple[int, int], int],
    units: Mapping[int, Assignment],
) -> int | None:
    """The unit that plans a published lesson (F1-W23).

    The unit its key names, while that unit still holds every module of the lesson.
    When a module moved to another teacher the key names a unit without it: the
    lesson goes to the unit that now holds all its modules, and to none when two
    units hold them (nothing may rewrite the slices of such a lesson). A module that
    left the selection moves to no unit, so the lesson stays with the key's unit.
    """
    if key_unit is None:
        return _linked_unit(class_ids, module_ids, unit_of_class_module, units)
    unit = units.get(key_unit)
    if unit is None:
        return key_unit
    held = {module.module_id for module in unit.modules}
    moved = {
        module_id
        for module_id in module_ids - held
        if any(
            unit_of_class_module.get((class_id, module_id)) not in (None, key_unit)
            for class_id in class_ids
        )
    }
    if not moved:
        return key_unit
    return _linked_unit(class_ids, module_ids, unit_of_class_module, units)


def _linked_unit(
    class_ids: set[int | None],
    module_ids: set[int],
    unit_of_class_module: Mapping[tuple[int, int], int],
    units: Mapping[int, Assignment],
) -> int | None:
    """The one unit that plans all these modules for exactly these classes, if any."""
    if None in class_ids or not module_ids:
        return None
    found = {
        unit_of_class_module.get((class_id, module_id))
        for class_id in class_ids
        for module_id in module_ids
    }
    if len(found) != 1 or None in found:
        return None
    unit_id = found.pop()
    return unit_id if set(units[unit_id].class_ids) == class_ids else None


def _recorded_teacher(
    recorded: int | None,
    unit_id: int | None,
    units: Mapping[int, Assignment] | None,
    unresolved: Set[int],
    identity: int,
) -> int | None:
    """The recorded teacher, only when it is not the one the lesson's unit plans with."""
    if identity in unresolved:
        return recorded
    if recorded is None or unit_id is None or not units or unit_id not in units:
        return None
    return recorded if recorded != units[unit_id].teacher_id else None


def _identity(stable_key: str) -> int:
    try:
        value = int(stable_key)
    except (TypeError, ValueError) as exc:
        raise SnapshotConfigurationError(
            "BASELINE_IDENTITY_INVALID",
            "O horário publicado não foi criado pela nova geração.",
        ) from exc
    if value <= 0:
        raise SnapshotConfigurationError(
            "BASELINE_IDENTITY_INVALID",
            "O horário publicado não foi criado pela nova geração.",
        )
    return value
