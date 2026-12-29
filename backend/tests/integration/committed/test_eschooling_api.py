"""Phase 6, step 6a/6b: eSchooling option, rows, missing codes, pass and changes.

Covers W18, W19, W21 and F6-D36, F6-R07, R08, R09, R18, R39, R40, R41, R53.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select

from app import models
from app.scheduler.infrastructure.models import (
    CurricularAssignment,
    SchedulerLessonLogV1,
    SchedulerLessonV1,
)
from app.services import school_year_reset_service
from tests._support.db_fixtures import (
    create_teacher_profile,
    create_teacher_user,
)
from tests._support.scheduler_v1 import (
    add_class_sharing_subject,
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
FRIDAY = date(2026, 9, 25)
FOUR_WEEKS_END = MONDAY + timedelta(days=27)
FILE_NOTICE = "O ficheiro fica disponível quando a escola entregar o modelo oficial."


def _headers(tag: str) -> dict[str, str]:
    return {"Authorization": f"Bearer test_eso_{tag}_admin|eso_{tag}_org"}


def _teacher_headers(tag: str) -> dict[str, str]:
    return {"Authorization": f"Bearer test_eso_{tag}_teacher|eso_{tag}_org"}


def _iso(value: date) -> str:
    return value.isoformat()


async def _base(
    db_session,
    tag: str,
    *,
    enabled: bool = True,
    codes: bool = True,
    class_code: str | None = "C1",
    room_code: str | None = "R1",
    subject_code: str | None = "S1",
    process_number: str | None = "P1",
    lesson_day: date | None = MONDAY,
    lesson_hour: int = 9,
    lesson_minutes: int = 60,
):
    seed = await seed_v1_assignment(
        db_session,
        clerk_user_id=f"eso_{tag}_admin",
        clerk_org_id=f"eso_{tag}_org",
    )
    seed.year.timezone = "UTC"
    settings_kwargs = {
        "organization_id": seed.organization.id,
        "school_start_date": date(2026, 9, 1),
        "school_hard_end_date": date(2027, 7, 31),
    }
    if enabled:
        settings_kwargs["eschooling_export_enabled"] = True
    db_session.add(models.OrganizationSettings(**settings_kwargs))
    version_row = await add_version(db_session, seed)
    seed.state.active_schedule_version_id = str(version_row.id)
    seed.state.school_year_publication_state = models.SchoolYearPublicationState.PUBLISHED
    if codes:
        seed.class_.external_code = class_code
        seed.room.external_code = room_code
        seed.subject.external_code = subject_code
        teacher = await db_session.get(models.Teacher, seed.assignment.teacher_id)
        teacher.process_number = process_number
    if lesson_day is not None:
        start, end = lesson_interval(lesson_day, lesson_hour, minutes=lesson_minutes)
        await add_lesson(
            db_session,
            seed,
            version_row,
            stable_key=f"{tag}-base",
            school_date=lesson_day,
            start=start,
            end=end,
        )
    await db_session.commit()
    return seed, version_row


async def _verify(async_client, tag: str, date_from: date = MONDAY, date_to: date = FRIDAY):
    return await async_client.get(
        f"{API}/exports/eschooling/verify",
        params={"date_from": _iso(date_from), "date_to": _iso(date_to)},
        headers=_headers(tag),
    )


async def _mark_passed(async_client, tag: str, date_from: date = MONDAY, date_to: date = FRIDAY):
    return await async_client.post(
        f"{API}/exports/eschooling/mark-passed",
        json={"date_from": _iso(date_from), "date_to": _iso(date_to)},
        headers=_headers(tag),
    )


async def _add_subject_lesson(
    db_session,
    seed,
    version,
    *,
    name: str,
    code: str,
    stable_key: str,
    day: date,
    hour: int,
    teacher_id: int | None = None,
    class_id: int | None = None,
    room_id: int | None = None,
):
    subject = models.Subject(
        name=name,
        organization_id=seed.organization.id,
        room_type_id=seed.subject.room_type_id,
        external_code=code,
    )
    db_session.add(subject)
    await db_session.flush()
    assignment = CurricularAssignment(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        class_id=class_id or seed.class_.id,
        subject_id=subject.id,
        teacher_id=teacher_id or seed.assignment.teacher_id,
    )
    db_session.add(assignment)
    await db_session.flush()
    start, end = lesson_interval(day, hour)
    lesson = await add_lesson(
        db_session,
        seed,
        version,
        stable_key=stable_key,
        school_date=day,
        start=start,
        end=end,
        assignment_id=assignment.id,
        room_id=room_id,
    )
    return subject, assignment, lesson


def _occurrence_log(
    seed,
    lesson_id: int,
    moment: datetime,
    *,
    decision: str | None,
) -> SchedulerLessonLogV1:
    return SchedulerLessonLogV1(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        lesson_id=lesson_id,
        status="OCCURRENCE",
        decision=decision,
        decided_at=moment if decision is not None else None,
        decided_by_membership_id=seed.membership.id if decision is not None else None,
        logged_by_membership_id=seed.membership.id,
        logged_at=moment,
        revision=1,
        created_at=moment,
        updated_at=moment,
    )


async def test_f6_r07_counts_hours_and_joint_lessons_per_class(async_client, db_session):
    seed, version = await _base(db_session, "r07", lesson_day=None)
    start, end = lesson_interval(MONDAY, 9)
    await add_lesson(
        db_session,
        seed,
        version,
        stable_key="r07-one",
        school_date=MONDAY,
        start=start,
        end=end,
    )
    start, end = lesson_interval(MONDAY, 11, minutes=120)
    await add_lesson(
        db_session,
        seed,
        version,
        stable_key="r07-two",
        school_date=MONDAY,
        start=start,
        end=end,
    )
    class_b, assignment_b, _link = await add_class_sharing_subject(
        db_session, seed, name="B", module_minutes=100
    )
    class_b.external_code = "C2"
    start, end = lesson_interval(TUESDAY, 10)
    await add_lesson(
        db_session,
        seed,
        version,
        stable_key="r07-joint",
        school_date=TUESDAY,
        start=start,
        end=end,
    )
    await add_lesson(
        db_session,
        seed,
        version,
        stable_key="r07-joint",
        school_date=TUESDAY,
        start=start,
        end=end,
        assignment_id=assignment_b.id,
    )
    await db_session.commit()

    response = await _verify(async_client, "r07", MONDAY, FOUR_WEEKS_END)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["enabled"] is True
    assert body["file_available"] is False
    assert body["file_notice"] == FILE_NOTICE
    assert body["missing_code_lessons"] == 0
    assert body["missing_codes"] == []
    assert body["manual_items"] == []
    assert body["total_rows"] == 5
    assert body["ready_count"] == 5
    assert len(body["rows"]) == 5
    assert body["can_mark_passed"] is True
    assert body["last_passed"] is None
    assert body["changes"] == []
    assert body["change_hours"] == 0

    class_a_rows = [row for row in body["rows"] if row["class_id"] == seed.class_.id]
    class_b_rows = [row for row in body["rows"] if row["class_id"] == class_b.id]
    assert len(class_a_rows) == 4
    assert len(class_b_rows) == 1
    assert [(row["start_time"], row["duration_minutes"]) for row in class_a_rows] == [
        ("09:00", 60),
        ("11:00", 60),
        ("12:00", 60),
        ("10:00", 60),
    ]
    assert class_b_rows[0]["class_code"] == "C2"
    assert class_b_rows[0]["start_time"] == "10:00"
    assert all(row["subject_code"] == "S1" for row in body["rows"])


async def test_f6_r08_missing_room_code_groups_error_and_blocks_mark_passed(
    async_client, db_session
):
    seed, version = await _base(db_session, "r08", lesson_day=None, room_code=None)
    for hour in (9, 10, 11):
        start, end = lesson_interval(MONDAY, hour)
        await add_lesson(
            db_session,
            seed,
            version,
            stable_key=f"r08-{hour}",
            school_date=MONDAY,
            start=start,
            end=end,
        )
    await db_session.commit()

    blocked = await _verify(async_client, "r08")
    assert blocked.status_code == 200, blocked.text
    body = blocked.json()
    assert body["missing_code_lessons"] == 3
    assert body["missing_codes"] == [
        {
            "entity_type": "room",
            "entity_id": seed.room.id,
            "name": "Sala",
            "affected_lessons": 3,
            "current_code": None,
            "course_id": None,
            "member_id": None,
        }
    ]
    assert body["rows"] == []
    assert body["ready_count"] == 0
    assert body["total_rows"] == 3
    assert body["can_mark_passed"] is False

    refused = await _mark_passed(async_client, "r08")
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"]["code"] == "eschooling_missing_codes"
    rows = list(
        (
            await db_session.scalars(
                select(models.ScheduleExport).where(
                    models.ScheduleExport.organization_id == seed.organization.id
                )
            )
        ).all()
    )
    assert rows == []

    patched = await async_client.patch(
        f"{API}/rooms/{seed.room.id}",
        json={"external_code": "R1"},
        headers=_headers("r08"),
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["external_code"] == "R1"

    ready = await _verify(async_client, "r08")
    assert ready.status_code == 200, ready.text
    ready_body = ready.json()
    assert ready_body["missing_code_lessons"] == 0
    assert ready_body["missing_codes"] == []
    assert ready_body["ready_count"] == 3
    assert ready_body["can_mark_passed"] is True

    passed = await _mark_passed(async_client, "r08")
    assert passed.status_code == 200, passed.text


async def test_f6_r09_pass_move_create_remove_produces_exact_3_changes(async_client, db_session):
    seed, version = await _base(db_session, "r09", codes=False, lesson_day=None)
    seed.class_.external_code = "C1"
    seed.room.external_code = "R1"
    teacher = await db_session.get(models.Teacher, seed.assignment.teacher_id)
    teacher.process_number = "P1"
    seed.subject.name = "Matemática"
    seed.subject.external_code = "MAT"
    start, end = lesson_interval(MONDAY, 9)
    await add_lesson(
        db_session,
        seed,
        version,
        stable_key="r09-mat",
        school_date=MONDAY,
        start=start,
        end=end,
    )
    _portuguese, _assignment, portuguese_lesson = await _add_subject_lesson(
        db_session,
        seed,
        version,
        name="Português",
        code="POR",
        stable_key="r09-por",
        day=MONDAY,
        hour=10,
    )
    await db_session.commit()

    passed = await _mark_passed(async_client, "r09", MONDAY, FOUR_WEEKS_END)
    assert passed.status_code == 200, passed.text
    passed_body = passed.json()
    assert passed_body["revision_number"] == 1
    assert passed_body["file_name"] == f"eschooling-{MONDAY}-{FOUR_WEEKS_END}.json"
    assert len(passed_body["sha256"]) == 64

    stored = (
        await db_session.scalars(
            select(models.ScheduleExport).where(
                models.ScheduleExport.organization_id == seed.organization.id,
                models.ScheduleExport.export_kind == "ESCHOOLING",
            )
        )
    ).all()
    assert len(stored) == 1
    assert len(stored[0].payload["rows"]) == 2

    math_lesson = await db_session.scalar(
        select(SchedulerLessonV1).where(
            SchedulerLessonV1.organization_id == seed.organization.id,
            SchedulerLessonV1.stable_key == "r09-mat",
        )
    )
    start, end = lesson_interval(TUESDAY, 10)
    portuguese_lesson.school_date = TUESDAY
    portuguese_lesson.starts_at = start
    portuguese_lesson.ends_at = end
    await db_session.delete(math_lesson)
    await _add_subject_lesson(
        db_session,
        seed,
        version,
        name="Inglês",
        code="ING",
        stable_key="r09-ing",
        day=WEDNESDAY,
        hour=9,
    )
    await db_session.commit()

    response = await _verify(async_client, "r09", MONDAY, FOUR_WEEKS_END)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["change_hours"] == 3
    assert len(body["changes"]) == 3
    assert [change["change_type"] for change in body["changes"]] == [
        "REMOVED",
        "MOVED",
        "CREATED",
    ]
    assert [change["label_pt"] for change in body["changes"]] == [
        "removida",
        "movida",
        "criada",
    ]
    removed, moved, created = body["changes"]
    assert removed["after"] is None
    assert removed["before"]["subject_name"] == "Matemática"
    assert moved["before"]["school_date"] == _iso(MONDAY)
    assert moved["before"]["start_time"] == "10:00"
    assert moved["after"]["school_date"] == _iso(TUESDAY)
    assert moved["after"]["start_time"] == "10:00"
    assert moved["after"]["subject_name"] == "Português"
    assert created["before"] is None
    assert created["after"]["subject_name"] == "Inglês"
    assert body["last_passed"]["date_from"] == _iso(MONDAY)
    assert body["last_passed"]["date_to"] == _iso(FOUR_WEEKS_END)
    assert body["last_passed"]["revision_number"] == 1


async def test_f6_r18_uses_imported_external_codes_and_process_number(async_client, db_session):
    seed, _version = await _base(
        db_session,
        "r18",
        class_code="10A",
        room_code="SALA-01",
        subject_code="DISC-42",
        process_number="PROC-7",
    )

    response = await _verify(async_client, "r18")

    assert response.status_code == 200, response.text
    rows = response.json()["rows"]
    assert len(rows) == 1
    row = rows[0]
    assert row["class_code"] == "10A"
    assert row["room_code"] == "SALA-01"
    assert row["subject_code"] == "DISC-42"
    assert row["teacher_process_number"] == "PROC-7"
    assert row["class_id"] == seed.class_.id
    assert row["subject_id"] == seed.subject.id
    assert row["teacher_id"] == seed.assignment.teacher_id
    assert row["room_id"] == seed.room.id
    assert row["grade_level"] == 10
    assert row["duration_minutes"] == 60
    assert row["cancelled"] is False


async def test_f6_r39_undo_gives_zero_changes_and_room_change_gives_mudou_de_sala(
    async_client, db_session
):
    seed, version = await _base(db_session, "r39", lesson_day=None)
    start, end = lesson_interval(MONDAY, 9)
    first = await add_lesson(
        db_session,
        seed,
        version,
        stable_key="r39-first",
        school_date=MONDAY,
        start=start,
        end=end,
    )
    room_two = models.Room(
        name="Sala Dois",
        capacity=25,
        organization_id=seed.organization.id,
        room_type_id=seed.room.room_type_id,
        external_code="R2",
    )
    db_session.add(room_two)
    await db_session.flush()
    start, end = lesson_interval(MONDAY, 10)
    second = await add_lesson(
        db_session,
        seed,
        version,
        stable_key="r39-second",
        school_date=MONDAY,
        start=start,
        end=end,
    )
    await db_session.commit()

    passed = await _mark_passed(async_client, "r39")
    assert passed.status_code == 200, passed.text

    start, end = lesson_interval(TUESDAY, 9)
    first.school_date = TUESDAY
    first.starts_at = start
    first.ends_at = end
    await db_session.commit()
    moved = await _verify(async_client, "r39")
    assert moved.status_code == 200, moved.text
    assert [change["change_type"] for change in moved.json()["changes"]] == ["MOVED"]

    start, end = lesson_interval(MONDAY, 9)
    first.school_date = MONDAY
    first.starts_at = start
    first.ends_at = end
    await db_session.commit()
    undone = await _verify(async_client, "r39")
    assert undone.status_code == 200, undone.text
    assert undone.json()["changes"] == []
    assert undone.json()["change_hours"] == 0

    second.room_id = room_two.id
    await db_session.commit()
    room_changed = await _verify(async_client, "r39")
    assert room_changed.status_code == 200, room_changed.text
    body = room_changed.json()
    assert body["change_hours"] == 1
    assert len(body["changes"]) == 1
    change = body["changes"][0]
    assert change["change_type"] == "ROOM_CHANGED"
    assert change["label_pt"] == "mudou de sala"
    assert change["before"]["room_id"] == seed.room.id
    assert change["after"]["room_id"] == room_two.id
    assert change["before"]["school_date"] == change["after"]["school_date"] == _iso(MONDAY)
    assert change["before"]["start_time"] == change["after"]["start_time"] == "10:00"


async def test_f6_r40_class_subject_code_overrides_subject_code(async_client, db_session):
    seed, version = await _base(db_session, "r40", lesson_day=None, subject_code="SUB")
    start, end = lesson_interval(MONDAY, 9)
    await add_lesson(
        db_session,
        seed,
        version,
        stable_key="r40-a",
        school_date=MONDAY,
        start=start,
        end=end,
    )
    class_b, assignment_b, _link = await add_class_sharing_subject(
        db_session, seed, name="B", module_minutes=100
    )
    class_b.external_code = "CB"
    start, end = lesson_interval(MONDAY, 10)
    await add_lesson(
        db_session,
        seed,
        version,
        stable_key="r40-b",
        school_date=MONDAY,
        start=start,
        end=end,
        assignment_id=assignment_b.id,
    )
    link_a = await db_session.scalar(
        select(models.ClassSubjectLink).where(
            models.ClassSubjectLink.organization_id == seed.organization.id,
            models.ClassSubjectLink.class_id == seed.class_.id,
            models.ClassSubjectLink.subject_id == seed.subject.id,
        )
    )
    link_a.external_code = "OWN-A"
    await db_session.commit()

    response = await _verify(async_client, "r40")
    assert response.status_code == 200, response.text
    codes = {row["class_id"]: row["subject_code"] for row in response.json()["rows"]}
    assert codes == {seed.class_.id: "OWN-A", class_b.id: "SUB"}


async def test_f6_r41_gap_and_substitution_vs_pending_absence_after_pass(async_client, db_session):
    seed, version = await _base(db_session, "r41", lesson_day=None)
    lessons = {}
    for hour in (9, 10, 11):
        start, end = lesson_interval(MONDAY, hour)
        lessons[hour] = await add_lesson(
            db_session,
            seed,
            version,
            stable_key=f"r41-{hour}",
            school_date=MONDAY,
            start=start,
            end=end,
        )
    await db_session.commit()

    passed = await _mark_passed(async_client, "r41")
    assert passed.status_code == 200, passed.text

    moment = datetime(2026, 9, 21, 7, tzinfo=UTC)
    substitute = await create_teacher_profile(
        db_session, organization_id=seed.organization.id, name="Prof. Substituto"
    )
    substitute.process_number = "P2"
    substitute_assignment = CurricularAssignment(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        class_id=seed.class_.id,
        subject_id=seed.subject.id,
        teacher_id=substitute.id,
    )
    substitute_timeslot = models.Timeslot(
        organization_id=seed.organization.id,
        day_of_week=0,
        start_time=datetime(2026, 1, 1, 9, 0).time(),
        end_time=datetime(2026, 1, 1, 10, 0).time(),
    )
    db_session.add_all((substitute_assignment, substitute_timeslot))
    await db_session.flush()
    source_log = _occurrence_log(seed, lessons[9].id, moment, decision="SUBSTITUTED")
    db_session.add(source_log)
    await db_session.flush()
    db_session.add(
        models.OperationalScheduleBlock(
            organization_id=seed.organization.id,
            origin_kind=models.OperationalBlockOrigin.V1,
            source_v1_lesson_log_id=source_log.id,
            substitute_curricular_assignment_id=substitute_assignment.id,
            date=MONDAY,
            timeslot_id=substitute_timeslot.id,
            room_id=seed.room.id,
            class_id=seed.class_.id,
            teacher_id=substitute.id,
            subject_id=seed.subject.id,
            module_id=seed.module.id,
            status=models.OperationalBlockStatus.ACTIVE,
            execution_status=models.OperationalBlockExecutionStatus.PENDING_LOG,
            created_by_membership_id=seed.membership.id,
        )
    )
    gap_log = _occurrence_log(seed, lessons[10].id, moment, decision="GAP")
    pending_log = _occurrence_log(seed, lessons[11].id, moment, decision=None)
    db_session.add_all((gap_log, pending_log))
    await db_session.commit()

    response = await _verify(async_client, "r41")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["change_hours"] == 2
    assert len(body["changes"]) == 2
    assert [change["change_type"] for change in body["changes"]] == ["SWAPPED", "SWAPPED"]
    assert all(change["label_pt"] == "trocada" for change in body["changes"])
    by_time = {change["before"]["start_time"]: change for change in body["changes"]}
    assert set(by_time) == {"09:00", "10:00"}
    assert by_time["09:00"]["after"]["teacher_id"] == substitute.id
    assert (
        by_time["09:00"]["after"]["teacher_process_number"]
        == (await db_session.get(models.Teacher, substitute.id)).process_number
    )
    assert by_time["10:00"]["before"]["cancelled"] is False
    assert by_time["10:00"]["after"]["cancelled"] is True

    pending_log.decision = "GAP"
    pending_log.decided_at = moment
    pending_log.decided_by_membership_id = seed.membership.id
    pending_log.updated_at = moment
    await db_session.commit()

    decided = await _verify(async_client, "r41")
    assert decided.status_code == 200, decided.text
    decided_body = decided.json()
    assert decided_body["change_hours"] == 3
    assert len(decided_body["changes"]) == 3
    assert any(
        change["before"]["start_time"] == "11:00" and change["after"]["cancelled"] is True
        for change in decided_body["changes"]
    )


async def test_f6_r53_reset_year_keeps_eschooling_pass_records_and_increments_revision(
    async_client, db_session
):
    seed, old_version = await _base(db_session, "r53")

    first = await _mark_passed(async_client, "r53")
    assert first.status_code == 200, first.text
    assert first.json()["revision_number"] == 1
    before = list(
        (
            await db_session.scalars(
                select(models.ScheduleExport)
                .where(
                    models.ScheduleExport.organization_id == seed.organization.id,
                    models.ScheduleExport.export_kind == "ESCHOOLING",
                )
                .order_by(models.ScheduleExport.id)
            )
        ).all()
    )
    assert len(before) == 1

    result = await school_year_reset_service.SchoolYearResetService(db_session).reset_year(
        seed.organization.id,
        reset_by_membership_id=seed.membership.id,
    )
    await db_session.commit()
    await db_session.refresh(seed.state)
    assert result.new_school_year_id == seed.year.id
    assert seed.state.active_schedule_version_id is None
    remaining = list(
        (
            await db_session.scalars(
                select(models.ScheduleExport).where(
                    models.ScheduleExport.organization_id == seed.organization.id,
                    models.ScheduleExport.export_kind == "ESCHOOLING",
                )
            )
        ).all()
    )
    assert len(remaining) == 1
    assert remaining[0].id == before[0].id

    new_version = await add_version(db_session, seed, digest="b" * 64)
    seed.state.active_schedule_version_id = str(new_version.id)
    start, end = lesson_interval(MONDAY, 10)
    await add_lesson(
        db_session,
        seed,
        new_version,
        stable_key="r53-after-reset",
        school_date=MONDAY,
        start=start,
        end=end,
    )
    await db_session.commit()

    second = await _mark_passed(async_client, "r53")
    assert second.status_code == 200, second.text
    assert second.json()["revision_number"] == 2
    rows = list(
        (
            await db_session.scalars(
                select(models.ScheduleExport)
                .where(
                    models.ScheduleExport.organization_id == seed.organization.id,
                    models.ScheduleExport.export_kind == "ESCHOOLING",
                )
                .order_by(models.ScheduleExport.id)
            )
        ).all()
    )
    assert len(rows) == 2
    assert rows[0].id == before[0].id
    assert rows[0].revision_number == 1
    assert rows[1].revision_number == 2
    assert rows[1].version_id == new_version.id
    assert old_version.id != new_version.id


async def test_eschooling_option_disabled_teacher_forbidden_and_limits(async_client, db_session):
    seed, version = await _base(db_session, "opt", enabled=False, lesson_day=None)

    settings = await async_client.get(f"{API}/exports/eschooling/settings", headers=_headers("opt"))
    assert settings.status_code == 200, settings.text
    assert settings.json() == {"enabled": False}

    off_verify = await _verify(async_client, "opt")
    assert off_verify.status_code == 200, off_verify.text
    off_body = off_verify.json()
    assert off_body["enabled"] is False
    assert off_body["file_available"] is False
    assert off_body["file_notice"] == FILE_NOTICE
    assert off_body["rows"] == []
    assert off_body["missing_codes"] == []
    assert off_body["manual_items"] == []
    assert off_body["changes"] == []
    assert off_body["missing_code_lessons"] == 0
    assert off_body["can_mark_passed"] is False

    disabled_pass = await _mark_passed(async_client, "opt")
    assert disabled_pass.status_code == 409, disabled_pass.text
    assert disabled_pass.json()["detail"]["code"] == "eschooling_disabled"

    await create_teacher_user(
        db_session,
        clerk_user_id="eso_opt_teacher",
        org_id=seed.organization.id,
        teacher_id=seed.assignment.teacher_id,
    )
    await db_session.commit()
    teacher = _teacher_headers("opt")
    forbidden = [
        await async_client.get(f"{API}/exports/eschooling/settings", headers=teacher),
        await async_client.put(
            f"{API}/exports/eschooling/settings", json={"enabled": True}, headers=teacher
        ),
        await async_client.get(
            f"{API}/exports/eschooling/verify",
            params={"date_from": _iso(MONDAY), "date_to": _iso(FRIDAY)},
            headers=teacher,
        ),
        await async_client.post(
            f"{API}/exports/eschooling/mark-passed",
            json={"date_from": _iso(MONDAY), "date_to": _iso(FRIDAY)},
            headers=teacher,
        ),
    ]
    assert [response.status_code for response in forbidden] == [403, 403, 403, 403]

    enabled = await async_client.put(
        f"{API}/exports/eschooling/settings",
        json={"enabled": True},
        headers=_headers("opt"),
    )
    assert enabled.status_code == 200, enabled.text
    assert enabled.json() == {"enabled": True}
    assert (
        await async_client.get(f"{API}/exports/eschooling/settings", headers=_headers("opt"))
    ).json() == {"enabled": True}

    start, end = lesson_interval(MONDAY, 9)
    await add_lesson(
        db_session,
        seed,
        version,
        stable_key="opt-lesson",
        school_date=MONDAY,
        start=start,
        end=end,
    )
    await db_session.commit()

    reversed_range = await _mark_passed(async_client, "opt", FRIDAY, MONDAY)
    assert reversed_range.status_code == 422, reversed_range.text
    too_long = await _mark_passed(async_client, "opt", MONDAY, MONDAY + timedelta(days=84))
    assert too_long.status_code == 422, too_long.text
    empty_range = await _mark_passed(
        async_client, "opt", FRIDAY + timedelta(days=7), FRIDAY + timedelta(days=14)
    )
    assert empty_range.status_code == 422, empty_range.text
    assert empty_range.json()["detail"]["code"] == "export_no_lessons"
    assert (
        list(
            (
                await db_session.scalars(
                    select(models.ScheduleExport).where(
                        models.ScheduleExport.organization_id == seed.organization.id,
                        models.ScheduleExport.export_kind == "ESCHOOLING",
                    )
                )
            ).all()
        )
        == []
    )


async def test_review_missing_codes_include_inline_edit_ids_and_partial_week_diff(
    async_client, db_session
):
    seed, version = await _base(
        db_session,
        "rev",
        lesson_day=None,
        class_code=None,
        room_code="S1",
        subject_code="SUB",
        process_number=None,
    )
    teacher = await db_session.get(models.Teacher, seed.assignment.teacher_id)
    assert teacher is not None and teacher.organization_membership_id is not None
    membership = await db_session.get(
        models.OrganizationMembership, teacher.organization_membership_id
    )
    assert membership is not None
    account = await db_session.get(models.User, membership.account_id)
    if account is not None and account.email.endswith(".invalid"):
        account.email = "rev-teacher@example.com"
    mon_start, mon_end = lesson_interval(MONDAY, 9)
    thu = MONDAY + timedelta(days=3)
    thu_start, thu_end = lesson_interval(thu, 9)
    await add_lesson(
        db_session,
        seed,
        version,
        stable_key="rev-mon",
        school_date=MONDAY,
        start=mon_start,
        end=mon_end,
    )
    thu_lesson = await add_lesson(
        db_session,
        seed,
        version,
        stable_key="rev-thu",
        school_date=thu,
        start=thu_start,
        end=thu_end,
    )
    await db_session.commit()

    verify_missing = await _verify(async_client, "rev", MONDAY, FRIDAY)
    assert verify_missing.status_code == 200, verify_missing.text
    by_type = {row["entity_type"]: row for row in verify_missing.json()["missing_codes"]}
    assert by_type["class"]["course_id"] == seed.course.id
    assert by_type["teacher"]["member_id"] == teacher.organization_membership_id

    # Fill codes via the real inline-edit endpoints.
    cls_patch = await async_client.patch(
        f"{API}/courses/{seed.course.id}/classes/{seed.class_.id}",
        json={"external_code": "TURMA-REV"},
        headers=_headers("rev"),
    )
    assert cls_patch.status_code == 200, cls_patch.text
    mem_patch = await async_client.patch(
        f"{API}/members/{teacher.organization_membership_id}",
        json={"process_number": "P-REV"},
        headers=_headers("rev"),
    )
    assert mem_patch.status_code == 200, mem_patch.text

    # Pass full week Mon-Fri, then pass a partial Mon-Tue overlay, then change Thu.
    full_pass = await _mark_passed(async_client, "rev", MONDAY, FRIDAY)
    assert full_pass.status_code == 200, full_pass.text
    partial_pass = await _mark_passed(async_client, "rev", MONDAY, MONDAY + timedelta(days=1))
    assert partial_pass.status_code == 200, partial_pass.text

    room_b = models.Room(
        organization_id=seed.organization.id,
        name="Sala Rev B",
        capacity=30,
        external_code="S2",
        room_type_id=seed.room.room_type_id,
    )
    db_session.add(room_b)
    await db_session.flush()
    thu_lesson.room_id = room_b.id
    await db_session.commit()

    verify_after = await _verify(async_client, "rev", MONDAY, FRIDAY)
    assert verify_after.status_code == 200, verify_after.text
    changes = verify_after.json()["changes"]
    assert [c["change_type"] for c in changes] == ["ROOM_CHANGED"]
    assert changes[0]["before"]["school_date"] == _iso(thu)
