"""Phase 6, step 3b: the server cuts visibility and restricts scheduler routes.

Covers W09 and W10 with risks F6-R01, R02, R06, R12, R25, R26, R27 and R28.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time

import pytest
from sqlalchemy import select

from app import models
from app.scheduler.infrastructure.models import (
    SchedulerLessonLogV1,
    SchedulerLessonSliceV1,
)
from app.services import foundation_service
from tests._support.db_fixtures import (
    create_teacher_profile,
    create_teacher_user,
    ensure_membership_capabilities,
)
from tests._support.scheduler_v1 import (
    add_lesson,
    add_version,
    lesson_interval,
    seed_v1_assignment,
)

pytestmark = pytest.mark.postgresql

API = "/api/v1"
MONDAY = date(2026, 9, 21)
TUESDAY = date(2026, 9, 22)
WEDNESDAY = date(2026, 9, 23)
THURSDAY = date(2026, 9, 24)
FRIDAY = date(2026, 9, 25)
BEFORE_WEEK = date(2026, 9, 20)
FREE_TODAY = date(2026, 11, 9)
FREE_UNPUBLISHED = date(2026, 11, 10)


async def _seed(
    db_session,
    *,
    tag: str,
    enabled: bool = True,
    published_until: date | None = WEDNESDAY,
    with_version: bool = True,
    public: bool = False,
    free_rooms: bool = False,
    teacher: bool = True,
):
    seed = await seed_v1_assignment(
        db_session,
        clerk_user_id=f"vis_{tag}_admin",
        clerk_org_id=f"vis_{tag}_org",
    )
    settings = models.OrganizationSettings(
        organization_id=seed.organization.id,
        school_start_date=date(2026, 9, 1),
        school_hard_end_date=date(2027, 7, 31),
        publish_by_periods_enabled=enabled,
        public_timetable_enabled=public,
        public_timetable_token=_public_token(tag) if public else None,
        free_rooms_enabled=free_rooms,
        free_rooms_token=_free_rooms_token(tag) if free_rooms else None,
    )
    db_session.add(settings)
    seed.state.published_until = published_until
    version = None
    if with_version:
        version = await add_version(db_session, seed, status="ACTIVE")
        seed.state.active_schedule_version_id = str(version.id)
        seed.state.school_year_publication_state = models.SchoolYearPublicationState.PUBLISHED
    if teacher:
        await create_teacher_user(
            db_session,
            clerk_user_id=f"vis_{tag}_teacher",
            org_id=seed.organization.id,
            teacher_id=seed.assignment.teacher_id,
        )
    await db_session.commit()
    return seed, version


def _admin(tag: str) -> dict[str, str]:
    return {"Authorization": f"Bearer test_vis_{tag}_admin"}


def _teacher(tag: str) -> dict[str, str]:
    return {"Authorization": f"Bearer test_vis_{tag}_teacher"}


def _public_token(tag: str) -> str:
    return f"vis_{tag}_public"


def _free_rooms_token(tag: str) -> str:
    return f"vis_{tag}_rooms"


async def _lesson(
    db_session,
    seed,
    version,
    *,
    key: str,
    day: date,
    hour: int = 9,
    slice_minutes: int | None = None,
):
    start, end = lesson_interval(day, hour)
    lesson = await add_lesson(
        db_session,
        seed,
        version,
        stable_key=key,
        school_date=day,
        start=start,
        end=end,
        credit_minutes=slice_minutes or 60,
    )
    if slice_minutes is not None:
        db_session.add(
            SchedulerLessonSliceV1(
                organization_id=seed.organization.id,
                school_year_id=seed.year.id,
                lesson_id=lesson.id,
                module_id=seed.module.id,
                offset_minutes=0,
                minutes=slice_minutes,
            )
        )
        await db_session.flush()
    return lesson


async def _lesson_log(db_session, lesson_id: int) -> SchedulerLessonLogV1 | None:
    await db_session.commit()
    return await db_session.scalar(
        select(SchedulerLessonLogV1)
        .where(SchedulerLessonLogV1.lesson_id == lesson_id)
        .execution_options(populate_existing=True)
    )


async def _block_log(db_session, block_id: int) -> models.LessonLog | None:
    await db_session.commit()
    return await db_session.scalar(
        select(models.LessonLog)
        .where(models.LessonLog.operational_block_id == block_id)
        .execution_options(populate_existing=True)
    )


async def _role_type_id(db_session, org_id: int, code: str) -> int:
    value = await db_session.scalar(
        select(models.SchoolRoleType.id).where(
            models.SchoolRoleType.organization_id == org_id,
            models.SchoolRoleType.code == code,
        )
    )
    assert value is not None
    return value


def _substituted_log(seed, lesson_id: int, moment: datetime) -> SchedulerLessonLogV1:
    return SchedulerLessonLogV1(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        lesson_id=lesson_id,
        status="OCCURRENCE",
        decision="SUBSTITUTED",
        decided_at=moment,
        decided_by_membership_id=seed.membership.id,
        logged_by_membership_id=seed.membership.id,
        logged_at=moment,
        created_at=moment,
        updated_at=moment,
    )


def _substitution_block(seed, log, timeslot, *, day: date):
    return models.OperationalScheduleBlock(
        organization_id=seed.organization.id,
        origin_kind=models.OperationalBlockOrigin.V1,
        source_v1_lesson_log_id=log.id,
        substitute_curricular_assignment_id=seed.assignment.id,
        date=day,
        timeslot_id=timeslot.id,
        room_id=seed.room.id,
        class_id=seed.class_.id,
        teacher_id=seed.assignment.teacher_id,
        subject_id=seed.subject.id,
        status=models.OperationalBlockStatus.ACTIVE,
        execution_status=models.OperationalBlockExecutionStatus.PENDING_LOG,
    )


def _freeze_school_today(monkeypatch, day: date) -> None:
    from app.services import grid_version_service

    async def _today(db, organization_id):
        return day

    monkeypatch.setattr(grid_version_service, "school_today", _today)


# ============================================================
#  W09 — visibility cut
# ============================================================


async def test_r01_teacher_sees_empty_unpublished_week_and_direction_sees_lessons(
    async_client, db_session
):
    seed, version = await _seed(
        db_session,
        tag="r01",
        enabled=True,
        published_until=BEFORE_WEEK,
    )
    await _lesson(db_session, seed, version, key="r01-mon", day=MONDAY)
    await _lesson(db_session, seed, version, key="r01-thu", day=THURSDAY)
    await db_session.commit()

    week_params = {"week_start": MONDAY.isoformat(), "teacher_id": seed.assignment.teacher_id}
    teacher_week = await async_client.get(
        f"{API}/schedule/week",
        params=week_params,
        headers=_teacher("r01"),
    )
    assert teacher_week.status_code == 200, teacher_week.text
    assert teacher_week.json() == []

    horizon = await async_client.get(f"{API}/schedule/me/horizon", headers=_teacher("r01"))
    assert horizon.status_code == 200, horizon.text
    horizon_body = horizon.json()
    assert horizon_body["publish_by_periods_enabled"] is True
    assert horizon_body["published_until"] == BEFORE_WEEK.isoformat()

    admin_week = await async_client.get(
        f"{API}/schedule/week",
        params=week_params,
        headers=_admin("r01"),
    )
    assert admin_week.status_code == 200, admin_week.text
    assert [slot["date"] for slot in admin_week.json()] == [
        MONDAY.isoformat(),
        THURSDAY.isoformat(),
    ]


async def test_r02_option_off_keeps_every_day_visible(async_client, db_session):
    seed, version = await _seed(
        db_session,
        tag="r02",
        enabled=False,
        published_until=WEDNESDAY,
        public=True,
    )
    await _lesson(db_session, seed, version, key="r02-mon", day=MONDAY)
    await _lesson(db_session, seed, version, key="r02-thu", day=THURSDAY)
    await db_session.commit()

    teacher_week = await async_client.get(
        f"{API}/schedule/week",
        params={"week_start": MONDAY.isoformat(), "teacher_id": seed.assignment.teacher_id},
        headers=_teacher("r02"),
    )
    assert teacher_week.status_code == 200, teacher_week.text
    assert [slot["date"] for slot in teacher_week.json()] == [
        MONDAY.isoformat(),
        THURSDAY.isoformat(),
    ]

    token = _public_token("r02")
    summary = await async_client.get(f"{API}/public/timetables/{token}")
    assert summary.status_code == 200, summary.text
    summary_body = summary.json()
    assert summary_body["publish_by_periods_enabled"] is False
    assert summary_body["published_until"] is None

    public_week = await async_client.get(
        f"{API}/public/timetables/{token}/week",
        params={"class_id": seed.class_.id, "week_start": MONDAY.isoformat()},
    )
    assert public_week.status_code == 200, public_week.text
    assert [slot["date"] for slot in public_week.json()] == [
        MONDAY.isoformat(),
        THURSDAY.isoformat(),
    ]

    horizon = await async_client.get(f"{API}/schedule/me/horizon", headers=_teacher("r02"))
    assert horizon.status_code == 200, horizon.text
    assert horizon.json()["publish_by_periods_enabled"] is False
    assert horizon.json()["published_until"] is None


async def test_r12_split_week_shows_only_published_days_to_teacher_and_link(
    async_client, db_session
):
    seed, version = await _seed(
        db_session,
        tag="r12",
        enabled=True,
        published_until=WEDNESDAY,
        public=True,
    )
    for index, day in enumerate((MONDAY, WEDNESDAY, THURSDAY, FRIDAY)):
        await _lesson(db_session, seed, version, key=f"r12-{index}", day=day)
    await db_session.commit()

    teacher_week = await async_client.get(
        f"{API}/schedule/week",
        params={"week_start": MONDAY.isoformat(), "teacher_id": seed.assignment.teacher_id},
        headers=_teacher("r12"),
    )
    assert teacher_week.status_code == 200, teacher_week.text
    assert [slot["date"] for slot in teacher_week.json()] == [
        MONDAY.isoformat(),
        WEDNESDAY.isoformat(),
    ]

    admin_week = await async_client.get(
        f"{API}/schedule/week",
        params={"week_start": MONDAY.isoformat(), "class_id": seed.class_.id},
        headers=_admin("r12"),
    )
    assert admin_week.status_code == 200, admin_week.text
    assert [slot["date"] for slot in admin_week.json()] == [
        MONDAY.isoformat(),
        WEDNESDAY.isoformat(),
        THURSDAY.isoformat(),
        FRIDAY.isoformat(),
    ]

    token = _public_token("r12")
    summary = await async_client.get(f"{API}/public/timetables/{token}")
    assert summary.status_code == 200, summary.text
    summary_body = summary.json()
    assert summary_body["publish_by_periods_enabled"] is True
    assert summary_body["published_until"] == WEDNESDAY.isoformat()

    public_week = await async_client.get(
        f"{API}/public/timetables/{token}/week",
        params={"class_id": seed.class_.id, "week_start": MONDAY.isoformat()},
    )
    assert public_week.status_code == 200, public_week.text
    assert [slot["date"] for slot in public_week.json()] == [
        MONDAY.isoformat(),
        WEDNESDAY.isoformat(),
    ]


async def test_r06_substitution_on_a_published_day_is_visible_immediately(async_client, db_session):
    seed, version = await _seed(
        db_session,
        tag="r06",
        enabled=True,
        published_until=TUESDAY,
        public=True,
    )
    source_lesson = await _lesson(db_session, seed, version, key="r06-tue", day=TUESDAY, hour=9)
    await _lesson(db_session, seed, version, key="r06-thu", day=THURSDAY, hour=9)
    timeslot = models.Timeslot(
        organization_id=seed.organization.id,
        day_of_week=TUESDAY.weekday(),
        start_time=time(10),
        end_time=time(11),
    )
    db_session.add(timeslot)
    await db_session.flush()
    log = _substituted_log(seed, source_lesson.id, datetime(2026, 9, 22, 8, tzinfo=UTC))
    db_session.add(log)
    await db_session.flush()
    db_session.add(_substitution_block(seed, log, timeslot, day=TUESDAY))
    await db_session.commit()

    teacher_week = await async_client.get(
        f"{API}/schedule/week",
        params={"week_start": MONDAY.isoformat(), "teacher_id": seed.assignment.teacher_id},
        headers=_teacher("r06"),
    )
    assert teacher_week.status_code == 200, teacher_week.text
    assert [(slot["date"], slot["block_source"]) for slot in teacher_week.json()] == [
        (TUESDAY.isoformat(), "operational")
    ]

    public_week = await async_client.get(
        f"{API}/public/timetables/{_public_token('r06')}/week",
        params={"class_id": seed.class_.id, "week_start": MONDAY.isoformat()},
    )
    assert public_week.status_code == 200, public_week.text
    assert [(slot["date"], slot["status"]) for slot in public_week.json()] == [
        (TUESDAY.isoformat(), "SCHEDULED")
    ]


# ============================================================
#  W10 — direction-only scheduler read routes (F6-R25)
# ============================================================


@pytest.mark.parametrize(("enabled", "tag"), [(True, "w10_on"), (False, "w10_off")])
async def test_r25_w10_scheduler_read_routes_are_direction_only(
    async_client, db_session, enabled, tag
):
    await _seed(db_session, tag=tag, enabled=enabled, published_until=None)
    urls = (
        f"{API}/scheduler/status",
        f"{API}/scheduler/jobs/1",
        f"{API}/scheduler/drafts/current",
        f"{API}/scheduler/drafts/1/diff",
        f"{API}/scheduler/deadline-authorizations",
    )
    responses = [await async_client.get(url, headers=_teacher(tag)) for url in urls]

    assert [response.status_code for response in responses] == [403] * len(urls)
    admin_status = await async_client.get(urls[0], headers=_admin(tag))
    assert admin_status.status_code == 200, admin_status.text


# ============================================================
#  F6-R26 — roles week hidden, fixed roles intact
# ============================================================


async def test_r26_teacher_role_week_hides_unpublished_days_and_fixed_roles_stay(
    async_client, db_session
):
    seed, _version = await _seed(
        db_session,
        tag="r26",
        enabled=True,
        published_until=BEFORE_WEEK,
    )
    org_id = seed.organization.id
    teacher_id = seed.assignment.teacher_id
    await foundation_service.ensure_default_role_types(db_session, org_id)
    dc_type_id = await _role_type_id(db_session, org_id, "DC")
    dt_type_id = await _role_type_id(db_session, org_id, "DT")

    monday_slot = models.Timeslot(
        organization_id=org_id, day_of_week=0, start_time=time(9), end_time=time(10)
    )
    tuesday_slot = models.Timeslot(
        organization_id=org_id, day_of_week=1, start_time=time(9), end_time=time(10)
    )
    thursday_slot = models.Timeslot(
        organization_id=org_id, day_of_week=3, start_time=time(9), end_time=time(10)
    )
    db_session.add_all((monday_slot, tuesday_slot, thursday_slot))
    await db_session.flush()

    protected = models.TeacherRole(
        organization_id=org_id,
        teacher_id=teacher_id,
        role_type_id=dc_type_id,
        annual_minutes=4800,
        protected=True,
    )
    role = models.TeacherRole(
        organization_id=org_id,
        teacher_id=teacher_id,
        role_type_id=dt_type_id,
        annual_minutes=2400,
        protected=False,
    )
    db_session.add_all((protected, role))
    await db_session.flush()
    db_session.add(
        models.TeacherRoleSlot(
            organization_id=org_id,
            teacher_role_id=protected.id,
            timeslot_id=monday_slot.id,
            week=1,
        )
    )
    meeting = models.SchoolMeeting(
        organization_id=org_id,
        title="Reunião semanal",
        date=TUESDAY,
        start_time=time(9),
        end_time=time(10),
        role_type_id=dc_type_id,
        participant_mode="LISTED",
    )
    db_session.add(meeting)
    await db_session.flush()
    db_session.add(
        models.SchoolMeetingTeacher(
            organization_id=org_id,
            meeting_id=meeting.id,
            teacher_id=teacher_id,
        )
    )
    await db_session.commit()

    url = f"{API}/teachers/{teacher_id}/roles/week"
    params = {"week_start": MONDAY.isoformat()}

    hidden = await async_client.get(url, params=params, headers=_teacher("r26"))
    assert hidden.status_code == 200, hidden.text
    assert hidden.json()["entries"] == []

    visible = await async_client.get(url, params=params, headers=_admin("r26"))
    assert visible.status_code == 200, visible.text
    entries = visible.json()["entries"]
    assert {entry["kind"] for entry in entries} == {"protected_role", "meeting", "role"}
    assert [entry["day_of_week"] for entry in entries if entry["kind"] == "role"] == [3]

    fixed = await async_client.get(f"{API}/teachers/{teacher_id}/roles", headers=_teacher("r26"))
    assert fixed.status_code == 200, fixed.text
    assert {item["id"] for item in fixed.json()} == {protected.id, role.id}

    state = await db_session.get(models.SchedulerSchoolYearState, seed.state.id)
    state.published_until = WEDNESDAY
    await db_session.commit()

    partial = await async_client.get(url, params=params, headers=_teacher("r26"))
    assert partial.status_code == 200, partial.text
    partial_entries = partial.json()["entries"]
    assert {entry["day_of_week"] for entry in partial_entries} == {0, 1}
    assert all(entry["kind"] != "role" for entry in partial_entries)

    # An unpublished Thursday meeting of the same role type must not shrink Mon-Wed flexible roles.
    thursday_meeting = models.SchoolMeeting(
        organization_id=org_id,
        title="Reunião por publicar",
        date=THURSDAY,
        start_time=time(9),
        end_time=time(10),
        role_type_id=dt_type_id,
        participant_mode="LISTED",
    )
    db_session.add(thursday_meeting)
    await db_session.flush()
    db_session.add(
        models.SchoolMeetingTeacher(
            organization_id=org_id,
            meeting_id=thursday_meeting.id,
            teacher_id=teacher_id,
        )
    )
    # Give Tuesday an extra free slot so a flexible DT role fits inside Mon-Wed.
    tuesday_late = models.Timeslot(
        organization_id=org_id, day_of_week=1, start_time=time(10), end_time=time(11)
    )
    db_session.add(tuesday_late)
    await db_session.commit()

    teacher_split = await async_client.get(url, params=params, headers=_teacher("r26"))
    assert teacher_split.status_code == 200, teacher_split.text
    split_roles = [entry for entry in teacher_split.json()["entries"] if entry["kind"] == "role"]
    assert [entry["day_of_week"] for entry in split_roles] == [1]
    assert split_roles[0]["start_time"] == "10:00"
    admin_split = await async_client.get(url, params=params, headers=_admin("r26"))
    assert admin_split.status_code == 200, admin_split.text
    assert all(entry["kind"] != "role" for entry in admin_split.json()["entries"])


# ============================================================
#  F6-R27 — free rooms on an unpublished day
# ============================================================


async def test_r27_free_rooms_says_unpublished_for_a_day_not_published(
    async_client, db_session, monkeypatch
):
    _freeze_school_today(monkeypatch, FREE_TODAY)
    seed, _version = await _seed(
        db_session,
        tag="r27pub",
        enabled=True,
        published_until=FREE_TODAY,
        free_rooms=True,
    )
    db_session.add_all(
        (
            models.Timeslot(
                organization_id=seed.organization.id,
                day_of_week=FREE_TODAY.weekday(),
                start_time=time(9),
                end_time=time(10),
            ),
            models.Timeslot(
                organization_id=seed.organization.id,
                day_of_week=FREE_UNPUBLISHED.weekday(),
                start_time=time(9),
                end_time=time(10),
            ),
        )
    )
    await db_session.commit()

    token = _free_rooms_token("r27pub")
    published = await async_client.get(
        f"{API}/public/free-rooms/{token}",
        params={"day": FREE_TODAY.isoformat()},
    )
    assert published.status_code == 200, published.text
    assert published.json()["state"] == "OPEN"
    assert published.json()["buildings"]

    unpublished = await async_client.get(
        f"{API}/public/free-rooms/{token}",
        params={"day": FREE_UNPUBLISHED.isoformat()},
    )
    assert unpublished.status_code == 200, unpublished.text
    assert unpublished.json()["state"] == "UNPUBLISHED"
    assert unpublished.json()["buildings"] == []

    school_without_schedule, _ = await _seed(
        db_session,
        tag="r27nos",
        enabled=True,
        published_until=FREE_TODAY,
        with_version=False,
        free_rooms=True,
    )
    db_session.add(
        models.Timeslot(
            organization_id=school_without_schedule.organization.id,
            day_of_week=FREE_UNPUBLISHED.weekday(),
            start_time=time(9),
            end_time=time(10),
        )
    )
    await db_session.commit()

    no_schedule = await async_client.get(
        f"{API}/public/free-rooms/{_free_rooms_token('r27nos')}",
        params={"day": FREE_UNPUBLISHED.isoformat()},
    )
    assert no_schedule.status_code == 200, no_schedule.text
    assert no_schedule.json()["state"] == "NO_SCHEDULE"
    assert no_schedule.json()["buildings"] == []


# ============================================================
#  F6-R28 — teacher log on an unpublished day is 404 and writes nothing
# ============================================================


async def test_r28_hidden_lesson_and_block_logs_are_404_without_writes(async_client, db_session):
    seed, version = await _seed(db_session, tag="r28", enabled=True, published_until=WEDNESDAY)
    published_lesson = await _lesson(db_session, seed, version, key="r28-mon", day=MONDAY)
    hidden_lesson = await _lesson(db_session, seed, version, key="r28-thu", day=THURSDAY)
    source_lesson = await _lesson(
        db_session,
        seed,
        version,
        key="r28-fri",
        day=FRIDAY,
        slice_minutes=60,
    )
    timeslot = models.Timeslot(
        organization_id=seed.organization.id,
        day_of_week=FRIDAY.weekday(),
        start_time=time(9),
        end_time=time(10),
    )
    db_session.add(timeslot)
    await db_session.flush()
    source_log = _substituted_log(seed, source_lesson.id, datetime(2026, 9, 25, 8, tzinfo=UTC))
    db_session.add(source_log)
    await db_session.flush()
    block = _substitution_block(seed, source_log, timeslot, day=FRIDAY)
    db_session.add(block)
    await db_session.commit()

    teacher = _teacher("r28")
    hidden_payload = {"status": "OCCURRENCE", "summary": "Falta.", "notes": None}

    denied_lesson = await async_client.put(
        f"{API}/schedule/lessons/{hidden_lesson.id}/log",
        json=hidden_payload,
        headers=teacher,
    )
    assert denied_lesson.status_code == 404, denied_lesson.text
    assert denied_lesson.json()["detail"]["code"] == "scheduler_lesson_not_found"
    assert await _lesson_log(db_session, hidden_lesson.id) is None

    denied_block = await async_client.put(
        f"{API}/schedule/operational-blocks/{block.id}/log",
        json={"status": "COMPLETED", "summary": "Substituição.", "notes": None},
        headers=teacher,
    )
    assert denied_block.status_code == 404, denied_block.text
    assert denied_block.json()["detail"]["code"] == "operational_block_not_found"
    assert await _block_log(db_session, block.id) is None

    allowed_published = await async_client.put(
        f"{API}/schedule/lessons/{published_lesson.id}/log",
        json=hidden_payload,
        headers=teacher,
    )
    assert allowed_published.status_code == 200, allowed_published.text
    assert await _lesson_log(db_session, published_lesson.id) is not None

    admin = _admin("r28")
    allowed_direction = await async_client.put(
        f"{API}/schedule/lessons/{hidden_lesson.id}/log",
        json=hidden_payload,
        headers=admin,
    )
    assert allowed_direction.status_code == 200, allowed_direction.text
    assert await _lesson_log(db_session, hidden_lesson.id) is not None

    allowed_block = await async_client.put(
        f"{API}/schedule/operational-blocks/{block.id}/log",
        json={"status": "COMPLETED", "summary": "Substituição.", "notes": None},
        headers=admin,
    )
    assert allowed_block.status_code == 200, allowed_block.text
    assert await _block_log(db_session, block.id) is not None


# ============================================================
#  Direction who also teaches sees everything
# ============================================================


async def test_direction_who_also_teaches_sees_everything(async_client, db_session):
    seed, version = await _seed(
        db_session,
        tag="both",
        enabled=True,
        published_until=BEFORE_WEEK,
    )
    org_id = seed.organization.id
    teacher_id = seed.assignment.teacher_id
    await foundation_service.ensure_default_role_types(db_session, org_id)
    dc_type_id = await _role_type_id(db_session, org_id, "DC")
    monday_slot = models.Timeslot(
        organization_id=org_id, day_of_week=0, start_time=time(9), end_time=time(10)
    )
    db_session.add(monday_slot)
    await db_session.flush()
    protected = models.TeacherRole(
        organization_id=org_id,
        teacher_id=teacher_id,
        role_type_id=dc_type_id,
        annual_minutes=4800,
        protected=True,
    )
    db_session.add(protected)
    await db_session.flush()
    db_session.add(
        models.TeacherRoleSlot(
            organization_id=org_id,
            teacher_role_id=protected.id,
            timeslot_id=monday_slot.id,
            week=1,
        )
    )
    hidden_lesson = await _lesson(db_session, seed, version, key="both-mon", day=MONDAY)
    await _lesson(db_session, seed, version, key="both-thu", day=THURSDAY)

    admin_user = await db_session.get(models.User, seed.membership.account_id)
    await create_teacher_profile(
        db_session,
        organization_id=org_id,
        name="Direção professora",
        organization_membership_id=seed.membership.id,
    )
    await ensure_membership_capabilities(
        db_session,
        organization_id=org_id,
        user=admin_user,
        capabilities=[
            models.MembershipCapability.admin,
            models.MembershipCapability.teacher,
        ],
        teacher_access_mode=models.TeacherAccessMode.platform,
    )
    await db_session.commit()

    admin = _admin("both")
    week = await async_client.get(
        f"{API}/schedule/week",
        params={"week_start": MONDAY.isoformat(), "class_id": seed.class_.id},
        headers=admin,
    )
    assert week.status_code == 200, week.text
    assert [slot["date"] for slot in week.json()] == [MONDAY.isoformat(), THURSDAY.isoformat()]

    horizon = await async_client.get(f"{API}/schedule/me/horizon", headers=admin)
    assert horizon.status_code == 200, horizon.text

    roles = await async_client.get(
        f"{API}/teachers/{teacher_id}/roles/week",
        params={"week_start": MONDAY.isoformat()},
        headers=admin,
    )
    assert roles.status_code == 200, roles.text
    assert [entry["kind"] for entry in roles.json()["entries"]] == ["protected_role"]

    log = await async_client.put(
        f"{API}/schedule/lessons/{hidden_lesson.id}/log",
        json={"status": "OCCURRENCE", "summary": "Falta.", "notes": None},
        headers=admin,
    )
    assert log.status_code == 200, log.text
