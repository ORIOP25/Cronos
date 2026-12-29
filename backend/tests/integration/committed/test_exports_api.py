"""Phase 6, step 5c: export routes, schedule_export record, PDFs from batch reads.

Covers W13, W14, W17 and F6-R14, R17, R35, R36, R38, R48-R53 and F6-I05/F6-I07.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import threading
import time as time_module
import zipfile
from contextlib import contextmanager
from datetime import UTC, date, datetime, time, timedelta

import pytest
from sqlalchemy import event, select

from app import models, schemas
from app.scheduler.infrastructure import operations, publication
from app.scheduler.infrastructure.models import (
    CurricularAssignment,
    SchedulerGroupLessonV1,
    SchedulerLessonLogV1,
)
from app.services import (
    export_service,
    grid_version_service,
    school_year_reset_service,
)
from tests._support.db_fixtures import (
    create_teacher_profile,
    create_teacher_user,
    runtime_test_engine,
)
from tests._support.scheduler_v1 import (
    add_class_sharing_subject,
    add_lesson,
    add_version,
    lesson_interval,
    seed_v1_assignment,
)
from tests.unit.test_timetable_pdf import _count_pages, _extract_page_texts

pytestmark = pytest.mark.postgresql

API = "/api/v1"
MONDAY = date(2026, 9, 21)
TUESDAY = date(2026, 9, 22)
WEDNESDAY = date(2026, 9, 23)
FRIDAY = date(2026, 9, 25)
NO_LESSONS_MESSAGE = "Não há aulas nessas datas."
BUSY_MESSAGE = "Tente dentro de momentos."


def _headers(tag: str) -> dict[str, str]:
    return {"Authorization": f"Bearer test_exp_{tag}_admin|exp_{tag}_org"}


def _teacher_headers(tag: str) -> dict[str, str]:
    return {"Authorization": f"Bearer test_exp_{tag}_teacher|exp_{tag}_org"}


async def _base(
    db_session,
    tag: str,
    *,
    settings_enabled: bool = False,
    published_until: date | None = None,
    version: bool = True,
    lesson_day: date | None = MONDAY,
    lesson_hour: int = 9,
):
    seed = await seed_v1_assignment(
        db_session,
        clerk_user_id=f"exp_{tag}_admin",
        clerk_org_id=f"exp_{tag}_org",
    )
    db_session.add(
        models.OrganizationSettings(
            organization_id=seed.organization.id,
            school_start_date=date(2026, 9, 1),
            school_hard_end_date=date(2027, 7, 31),
            publish_by_periods_enabled=settings_enabled,
        )
    )
    seed.state.published_until = published_until
    version_row = await add_version(db_session, seed) if version else None
    if version_row is not None:
        seed.state.active_schedule_version_id = str(version_row.id)
        seed.state.school_year_publication_state = models.SchoolYearPublicationState.PUBLISHED
    if version_row is not None and lesson_day is not None:
        start, end = lesson_interval(lesson_day, lesson_hour)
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


async def _export(db_session, async_client, tag: str, **body):
    body.setdefault("mode", "classes")
    payload = {
        key: value.isoformat() if isinstance(value, date) else value for key, value in body.items()
    }
    return await async_client.post(
        f"{API}/exports/pdf",
        json=payload,
        headers=_headers(tag),
    )


async def _export_rows(db_session, organization_id: int) -> list[models.ScheduleExport]:
    return list(
        (
            await db_session.scalars(
                select(models.ScheduleExport)
                .where(models.ScheduleExport.organization_id == organization_id)
                .order_by(models.ScheduleExport.id)
            )
        ).all()
    )


@contextmanager
def _statement_counter():
    statements: list[str] = []
    engine = runtime_test_engine.sync_engine

    def record(_connection, _cursor, statement, _parameters, _context, _many):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", record)


async def _add_teacher_lesson(
    db_session,
    seed,
    version,
    *,
    name: str,
    day: date,
    hour: int,
    class_id: int | None = None,
    stable_key: str,
):
    teacher = await create_teacher_profile(
        db_session, organization_id=seed.organization.id, name=name
    )
    assignment = CurricularAssignment(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        class_id=class_id or seed.class_.id,
        subject_id=seed.subject.id,
        teacher_id=teacher.id,
    )
    db_session.add(assignment)
    await db_session.flush()
    start, end = lesson_interval(day, hour)
    await add_lesson(
        db_session,
        seed,
        version,
        stable_key=stable_key,
        school_date=day,
        start=start,
        end=end,
        assignment_id=assignment.id,
    )
    return teacher, assignment


def _gap_log(seed, lesson_id: int, moment: datetime) -> SchedulerLessonLogV1:
    return SchedulerLessonLogV1(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        lesson_id=lesson_id,
        status="OCCURRENCE",
        decision="GAP",
        decided_at=moment,
        decided_by_membership_id=seed.membership.id,
        logged_by_membership_id=seed.membership.id,
        logged_at=moment,
        revision=1,
        created_at=moment,
        updated_at=moment,
    )


# ---------------------------------------------------------------------------


async def test_f6_r14_export_classes_and_teachers_pdf_headers_and_record(async_client, db_session):
    seed, version = await _base(db_session, "r14")

    classes = await _export(
        db_session, async_client, "r14", date_from=MONDAY, date_to=FRIDAY, mode="classes"
    )
    assert classes.status_code == 200, classes.text
    assert classes.headers["content-type"].startswith("application/pdf")
    assert classes.content.startswith(b"%PDF-")
    assert _count_pages(classes.content) == 2
    assert classes.headers["cache-control"] == "no-store"
    assert classes.headers["x-export-revision"] == "1"
    assert classes.headers["x-export-unpublished-warning"] == "0"
    digest = hashlib.sha256(classes.content).hexdigest()
    assert classes.headers["x-export-sha256"] == digest
    disposition = classes.headers["content-disposition"]
    assert disposition.startswith("attachment; filename=")
    assert disposition.endswith('.pdf"')
    class_text = "\n".join(_extract_page_texts(classes.content))
    assert seed.organization.name in class_text
    assert "Turma: A" in class_text
    assert "Subject" in class_text
    assert "Prof. Teste" in class_text

    teachers = await _export(
        db_session, async_client, "r14", date_from=MONDAY, date_to=FRIDAY, mode="teachers"
    )
    assert teachers.status_code == 200, teachers.text
    assert teachers.headers["content-type"].startswith("application/pdf")
    assert teachers.content.startswith(b"%PDF-")
    assert _count_pages(teachers.content) == 2
    teacher_text = "\n".join(_extract_page_texts(teachers.content))
    assert "Professor: Prof. Teste" in teacher_text
    assert "Subject" in teacher_text

    rows = await _export_rows(db_session, seed.organization.id)
    assert [(row.export_kind, row.revision_number) for row in rows] == [
        ("PDF_CLASSES", 1),
        ("PDF_TEACHERS", 1),
    ]
    for row, response in zip(rows, (classes, teachers), strict=True):
        assert row.sha256 == hashlib.sha256(response.content).hexdigest()
        assert row.file_size_bytes == len(response.content)
        assert row.date_from == MONDAY and row.date_to == FRIDAY
        assert row.version_id == version.id
        assert row.input_revision == 0
        assert row.created_by_membership_id == seed.membership.id
        assert row.payload is None
        assert row.file_name in response.headers["content-disposition"]
    assert len({row.file_name for row in rows}) == 2


async def test_f6_r17_foreign_ids_are_404_and_teacher_is_403(async_client, db_session):
    seed, _ = await _base(db_session, "r17")
    other, _ = await _base(db_session, "r17other", version=False, lesson_day=None)
    await create_teacher_user(
        db_session,
        clerk_user_id="exp_r17_teacher",
        org_id=seed.organization.id,
        teacher_id=seed.assignment.teacher_id,
    )
    await db_session.commit()

    foreign_class = await _export(
        db_session,
        async_client,
        "r17",
        date_from=MONDAY,
        date_to=FRIDAY,
        mode="classes",
        class_id=other.class_.id,
    )
    foreign_teacher = await _export(
        db_session,
        async_client,
        "r17",
        date_from=MONDAY,
        date_to=FRIDAY,
        mode="teachers",
        teacher_id=other.assignment.teacher_id,
    )
    missing_class = await _export(
        db_session,
        async_client,
        "r17",
        date_from=MONDAY,
        date_to=FRIDAY,
        mode="classes",
        class_id=999_999,
    )
    missing_teacher = await _export(
        db_session,
        async_client,
        "r17",
        date_from=MONDAY,
        date_to=FRIDAY,
        mode="teachers",
        teacher_id=999_999,
    )
    assert [
        foreign_class.status_code,
        foreign_teacher.status_code,
        missing_class.status_code,
        missing_teacher.status_code,
    ] == [404, 404, 404, 404]

    denied = await async_client.post(
        f"{API}/exports/pdf",
        json={"date_from": str(MONDAY), "date_to": str(FRIDAY), "mode": "classes"},
        headers=_teacher_headers("r17"),
    )
    denied_context = await async_client.get(
        f"{API}/exports/context", headers=_teacher_headers("r17")
    )
    denied_history = await async_client.get(
        f"{API}/exports/history", headers=_teacher_headers("r17")
    )
    assert [denied.status_code, denied_context.status_code, denied_history.status_code] == [
        403,
        403,
        403,
    ]
    assert await _export_rows(db_session, seed.organization.id) == []


async def test_f6_r35_query_count_does_not_grow_with_classes_or_teachers(async_client, db_session):
    seed, version = await _base(db_session, "r35")
    for name in ("B", "C", "D", "E", "F"):
        class_model, assignment, _link = await add_class_sharing_subject(
            db_session, seed, name=name, module_minutes=100
        )
        start, end = lesson_interval(MONDAY, 10 + ord(name) % 3)
        await add_lesson(
            db_session,
            seed,
            version,
            stable_key=f"r35-{name}",
            school_date=MONDAY,
            start=start,
            end=end,
            assignment_id=assignment.id,
        )
    await db_session.commit()

    # Six classes already exist; measure the same request before and after two more.
    with _statement_counter() as classes_six:
        response = await _export(db_session, async_client, "r35", date_from=MONDAY, date_to=FRIDAY)
    assert response.status_code == 200, response.text
    classes_six_count = len(classes_six)

    for name in ("G", "H"):
        _class_model, assignment, _link = await add_class_sharing_subject(
            db_session, seed, name=name, module_minutes=100
        )
        start, end = lesson_interval(MONDAY, 14)
        await add_lesson(
            db_session,
            seed,
            version,
            stable_key=f"r35-{name}",
            school_date=MONDAY,
            start=start,
            end=end,
            assignment_id=assignment.id,
        )
    await db_session.commit()

    with _statement_counter() as classes_eight:
        response = await _export(db_session, async_client, "r35", date_from=MONDAY, date_to=FRIDAY)
    assert response.status_code == 200, response.text
    assert len(classes_eight) == classes_six_count

    # Teachers: the base teacher, plus two more with lessons, and later four more.
    teachers = [
        await _add_teacher_lesson(
            db_session,
            seed,
            version,
            name=f"Prof. R35 {index}",
            day=MONDAY,
            hour=11,
            stable_key=f"r35-teacher-{index}",
        )
        for index in range(2)
    ]
    await db_session.commit()
    with _statement_counter() as teachers_three:
        response = await _export(
            db_session, async_client, "r35", date_from=MONDAY, date_to=FRIDAY, mode="teachers"
        )
    assert response.status_code == 200, response.text
    teachers_three_count = len(teachers_three)
    assert teachers
    for index in range(2, 6):
        await _add_teacher_lesson(
            db_session,
            seed,
            version,
            name=f"Prof. R35 {index}",
            day=MONDAY,
            hour=11,
            stable_key=f"r35-teacher-{index}",
        )
    await db_session.commit()
    with _statement_counter() as teachers_seven:
        response = await _export(
            db_session, async_client, "r35", date_from=MONDAY, date_to=FRIDAY, mode="teachers"
        )
    assert response.status_code == 200, response.text
    assert len(teachers_seven) == teachers_three_count, (
        f"3 professores: {teachers_three_count} consultas; "
        f"7 professores: {len(teachers_seven)} consultas"
    )


async def test_f6_r36_pdf_matches_week_schedule_substitution_gap_joint_and_group(
    async_client, db_session
):
    seed, version = await _base(db_session, "r36", lesson_day=None)
    class_b, assignment_b, _link = await add_class_sharing_subject(
        db_session, seed, name="B", module_minutes=100
    )

    # Joint lesson: two rows with the same stable key, one per class.
    start, end = lesson_interval(MONDAY, 9)
    await add_lesson(
        db_session, seed, version, stable_key="r36-joint", school_date=MONDAY, start=start, end=end
    )
    await add_lesson(
        db_session,
        seed,
        version,
        stable_key="r36-joint",
        school_date=MONDAY,
        start=start,
        end=end,
        assignment_id=assignment_b.id,
    )

    # Lesson by to sit (GAP) in class A.
    gap_start, gap_end = lesson_interval(MONDAY, 11)
    gap_lesson = await add_lesson(
        db_session,
        seed,
        version,
        stable_key="r36-gap",
        school_date=MONDAY,
        start=gap_start,
        end=gap_end,
    )

    # Substituted lesson: the original class A lesson is replaced by another teacher.
    substitute = await create_teacher_profile(
        db_session, organization_id=seed.organization.id, name="Prof. Substituto"
    )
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
        start_time=time(14),
        end_time=time(15),
    )
    db_session.add_all((substitute_assignment, substitute_timeslot))
    await db_session.flush()
    sub_start, sub_end = lesson_interval(MONDAY, 13)
    source_lesson = await add_lesson(
        db_session,
        seed,
        version,
        stable_key="r36-sub",
        school_date=MONDAY,
        start=sub_start,
        end=sub_end,
    )
    moment = datetime(2026, 9, 21, 7, tzinfo=UTC)
    source_log = SchedulerLessonLogV1(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        lesson_id=source_lesson.id,
        status="OCCURRENCE",
        decision="SUBSTITUTED",
        decided_at=moment,
        decided_by_membership_id=seed.membership.id,
        logged_by_membership_id=seed.membership.id,
        logged_at=moment,
        revision=1,
        created_at=moment,
        updated_at=moment,
    )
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
    db_session.add(_gap_log(seed, gap_lesson.id, moment))

    # Group lesson with students of class A.
    group_room = models.Room(
        name="Sala Grupo",
        capacity=20,
        organization_id=seed.organization.id,
        room_type_id=seed.room.room_type_id,
    )
    db_session.add(group_room)
    await db_session.flush()
    group = models.StudentGroup(
        organization_id=seed.organization.id,
        name="Grupo X",
        teacher_id=seed.assignment.teacher_id,
        room_id=group_room.id,
        weekly_minutes=50,
        lessons_per_day=1,
        starts_on=MONDAY,
        ends_on=FRIDAY,
        class_count=1,
        classes=[
            models.StudentGroupClass(
                organization_id=seed.organization.id,
                class_id=seed.class_.id,
                student_count=5,
                linked=False,
            )
        ],
    )
    db_session.add(group)
    await db_session.flush()
    group_start, group_end = lesson_interval(MONDAY, 15)
    db_session.add(
        SchedulerGroupLessonV1(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            version_id=version.id,
            group_id=group.id,
            stable_key="r36-group",
            teacher_id=seed.assignment.teacher_id,
            room_id=group_room.id,
            starts_at=group_start,
            ends_at=group_end,
        )
    )
    await db_session.commit()

    slots = await operations.week_schedule(
        db_session,
        seed.organization.id,
        week_start=MONDAY,
        class_id=None,
        teacher_id=None,
        today=MONDAY,
        now_utc=moment,
    )
    assert slots is not None
    class_a_slots = [
        slot
        for slot in slots
        if slot.get("class_info") is not None and slot["class_info"]["id"] == seed.class_.id
    ]
    class_a_slots += [
        slot
        for slot in slots
        if slot["block_source"] == "group"
        and any(info["id"] == seed.class_.id for info in slot["class_infos"])
    ]
    assert {slot["block_source"] for slot in class_a_slots} == {"planned", "operational", "group"}
    assert len(class_a_slots) == 4
    assert class_b.id in {
        info["id"]
        for slot in slots
        if slot["block_source"] == "planned"
        for info in slot["class_infos"]
    }

    response = await _export(
        db_session, async_client, "r36", date_from=MONDAY, date_to=FRIDAY, mode="classes"
    )
    assert response.status_code == 200, response.text
    pages = _extract_page_texts(response.content)
    assert len(pages) == 4  # two pages per class, ordered by name
    class_a_grid, class_b_grid = pages[0], pages[2]
    assert "Sem aula — Subject" in class_a_grid  # GAP leaves "Sem aula"
    assert "Prof. Substituto" in class_a_grid  # substitution teacher
    assert "Grupo · Grupo X" in class_a_grid  # group lesson
    assert "Prof. Teste" in class_a_grid
    assert "Subject" in class_b_grid  # joint lesson appears in class B too
    assert "Prof. Teste" in class_b_grid
    assert "Sem aula" not in class_b_grid

    teachers = await _export(
        db_session, async_client, "r36", date_from=MONDAY, date_to=FRIDAY, mode="teachers"
    )
    assert teachers.status_code == 200, teachers.text
    teacher_pages = _extract_page_texts(teachers.content)
    # Two teachers with activity: "Prof. Substituto" and "Prof. Teste", two pages each.
    assert len(teacher_pages) == 4
    substitute_grid, seed_teacher_grid = teacher_pages[0], teacher_pages[2]
    assert "Subject" in substitute_grid
    assert "A" in substitute_grid
    assert "Sem aula —" in seed_teacher_grid
    assert "Grupo · Grupo X" in seed_teacher_grid
    assert "A, B" in seed_teacher_grid


async def test_f6_r38_f6_i05_repeat_export_same_bytes_and_revision_then_changes(
    async_client, db_session
):
    seed, _ = await _base(db_session, "r38")

    first = await _export(db_session, async_client, "r38", date_from=MONDAY, date_to=FRIDAY)
    second = await _export(db_session, async_client, "r38", date_from=MONDAY, date_to=FRIDAY)
    assert [first.status_code, second.status_code] == [200, 200]
    assert first.content == second.content
    assert first.headers["x-export-sha256"] == second.headers["x-export-sha256"]
    assert first.headers["x-export-revision"] == second.headers["x-export-revision"] == "1"

    seed.state.input_revision += 1
    await db_session.commit()
    third = await _export(db_session, async_client, "r38", date_from=MONDAY, date_to=FRIDAY)
    assert third.status_code == 200, third.text
    assert third.headers["x-export-revision"] == "2"
    assert third.headers["x-export-sha256"] != first.headers["x-export-sha256"]
    rows = await _export_rows(db_session, seed.organization.id)
    assert [row.revision_number for row in rows] == [1, 1, 2]
    assert [row.sha256 for row in rows] == [
        first.headers["x-export-sha256"],
        second.headers["x-export-sha256"],
        third.headers["x-export-sha256"],
    ]


async def test_f6_r48_warning_follows_publication_and_context_defaults(
    async_client, db_session, monkeypatch
):
    seed, version = await _base(
        db_session,
        "r48",
        settings_enabled=True,
        published_until=WEDNESDAY,
        lesson_day=MONDAY,
    )
    start, end = lesson_interval(FRIDAY, 9)
    await add_lesson(
        db_session, seed, version, stable_key="r48-fri", school_date=FRIDAY, start=start, end=end
    )
    await db_session.commit()

    inside = await _export(db_session, async_client, "r48", date_from=MONDAY, date_to=WEDNESDAY)
    outside = await _export(db_session, async_client, "r48", date_from=MONDAY, date_to=FRIDAY)
    assert [inside.status_code, outside.status_code] == [200, 200]
    assert inside.headers["x-export-unpublished-warning"] == "0"
    assert outside.headers["x-export-unpublished-warning"] == "1"

    context_inside = await async_client.get(
        f"{API}/exports/context",
        params={"date_from": str(MONDAY), "date_to": str(WEDNESDAY)},
        headers=_headers("r48"),
    )
    context_outside = await async_client.get(
        f"{API}/exports/context",
        params={"date_from": str(MONDAY), "date_to": str(FRIDAY)},
        headers=_headers("r48"),
    )
    assert context_inside.status_code == context_outside.status_code == 200
    assert context_inside.json()["unpublished_warning"] is False
    assert context_outside.json()["unpublished_warning"] is True
    body = context_inside.json()
    assert body["published_until"] == str(WEDNESDAY)
    assert body["publish_by_periods_enabled"] is True
    assert body["show_building"] is False
    assert body["revision_number"] == 1
    assert body["active_class_count"] == 1
    assert body["active_teacher_count"] == 1
    # Published default: 4 weeks ending on published_until, never before year start.
    default_context = await async_client.get(f"{API}/exports/context", headers=_headers("r48"))
    assert default_context.status_code == 200
    default_body = default_context.json()
    assert default_body["date_to"] == str(WEDNESDAY)
    assert default_body["date_from"] == "2026-09-01"
    history = default_body["history"]
    assert len(history) == 2
    assert history[0]["export_kind"] == "PDF_CLASSES"
    assert history[0]["file_name"] == outside.headers["content-disposition"].split('filename="', 1)[
        1
    ].rstrip('"')
    assert history[0]["sha256"] == outside.headers["x-export-sha256"]
    assert history[0]["file_size_bytes"] == len(outside.content)
    assert history[0]["revision_number"] == 1
    assert history[0]["exported_by_name"] == "Test User"
    assert history[1]["exported_by_name"] == "Test User"


async def test_context_defaults_without_publication_and_history_endpoint(
    async_client, db_session, monkeypatch
):
    async def frozen_today(_db, _organization_id):
        return date(2026, 10, 7)  # Wednesday

    monkeypatch.setattr(grid_version_service, "school_today", frozen_today)
    seed, _ = await _base(db_session, "ctx")

    response = await async_client.get(f"{API}/exports/context", headers=_headers("ctx"))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["date_from"] == "2026-10-05"
    assert body["date_to"] == "2026-11-01"
    assert body["publish_by_periods_enabled"] is False
    assert body["published_until"] is None
    assert body["unpublished_warning"] is False
    assert body["active_class_count"] == 1
    assert body["active_teacher_count"] == 1
    assert body["history"] == []

    async def before_year(_db, _organization_id):
        return date(2026, 8, 20)

    monkeypatch.setattr(grid_version_service, "school_today", before_year)
    before = await async_client.get(f"{API}/exports/context", headers=_headers("ctx"))
    assert before.status_code == 200, before.text
    assert before.json()["date_from"] == "2026-09-07"
    assert before.json()["date_to"] == "2026-10-04"

    await _export(db_session, async_client, "ctx", date_from=MONDAY, date_to=FRIDAY)
    history = await async_client.get(f"{API}/exports/history", headers=_headers("ctx"))
    assert history.status_code == 200
    entries = history.json()
    assert len(entries) == 1
    assert entries[0]["export_kind"] == "PDF_CLASSES"
    assert entries[0]["date_from"] == str(MONDAY)
    assert entries[0]["date_to"] == str(FRIDAY)
    assert entries[0]["exported_by_name"] == "Test User"
    assert seed.organization.id is not None


async def test_f6_r49_zip_has_unique_names_including_homonymous_teachers(async_client, db_session):
    seed, version = await _base(db_session, "r49", lesson_day=None)
    class_b, _assignment_b, _link = await add_class_sharing_subject(
        db_session, seed, name="B", module_minutes=100
    )
    await _add_teacher_lesson(
        db_session,
        seed,
        version,
        name="Ana Silva",
        day=MONDAY,
        hour=9,
        stable_key="r49-ana-1",
    )
    await _add_teacher_lesson(
        db_session,
        seed,
        version,
        name="Ana Silva",
        day=MONDAY,
        hour=10,
        class_id=class_b.id,
        stable_key="r49-ana-2",
    )
    empty_active = models.Class(
        name="C",
        size=20,
        start_year=2026,
        end_year=2029,
        grade_level=10,
        course_id=seed.course.id,
        organization_id=seed.organization.id,
    )
    archived = models.Class(
        name="Arquivada",
        size=20,
        start_year=2026,
        end_year=2029,
        grade_level=10,
        course_id=seed.course.id,
        organization_id=seed.organization.id,
        is_archived=True,
    )
    db_session.add_all((empty_active, archived))
    await db_session.commit()

    response = await _export(
        db_session, async_client, "r49", date_from=MONDAY, date_to=FRIDAY, mode="zip"
    )
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/zip")
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    names = archive.namelist()
    assert len(names) == len(set(name.casefold() for name in names))
    assert set(names) == {
        "A.pdf",
        "B.pdf",
        "C.pdf",
        "Ana Silva.pdf",
        "Ana Silva (2).pdf",
    }
    assert "Arquivada.pdf" not in names
    for name in names:
        assert archive.read(name).startswith(b"%PDF-")
    rows = await _export_rows(db_session, seed.organization.id)
    assert [row.export_kind for row in rows] == ["PDF_ZIP"]
    assert rows[0].file_name in response.headers["content-disposition"]
    assert rows[0].sha256 == hashlib.sha256(response.content).hexdigest()


async def test_f6_r50_building_name_only_with_more_than_one_building(async_client, db_session):
    seed, _ = await _base(db_session, "r50")
    building = await db_session.scalar(
        select(models.SchoolBuilding).where(
            models.SchoolBuilding.organization_id == seed.organization.id
        )
    )
    assert building is not None
    seed.class_.building_id = building.id
    seed.room.building_id = building.id
    await db_session.commit()

    single = await _export(db_session, async_client, "r50", date_from=MONDAY, date_to=FRIDAY)
    assert single.status_code == 200, single.text
    single_text = "\n".join(_extract_page_texts(single.content))
    assert building.name not in single_text
    context_one = await async_client.get(f"{API}/exports/context", headers=_headers("r50"))
    assert context_one.json()["show_building"] is False

    db_session.add(
        models.SchoolBuilding(
            organization_id=seed.organization.id,
            name="Edifício Dois",
            code="E2",
            has_own_grid=False,
            sort_order=1,
        )
    )
    await db_session.commit()
    multiple = await _export(db_session, async_client, "r50", date_from=MONDAY, date_to=FRIDAY)
    assert multiple.status_code == 200, multiple.text
    multiple_text = "\n".join(_extract_page_texts(multiple.content))
    assert building.name in multiple_text
    context_two = await async_client.get(f"{API}/exports/context", headers=_headers("r50"))
    assert context_two.json()["show_building"] is True


async def test_f6_r51_twelve_weeks_allowed_and_one_more_day_rejected(async_client, db_session):
    seed, _ = await _base(db_session, "r51")
    twelve = await _export(
        db_session,
        async_client,
        "r51",
        date_from=MONDAY,
        date_to=MONDAY + timedelta(days=83),
    )
    assert twelve.status_code == 200, twelve.text
    assert twelve.content.startswith(b"%PDF-")

    too_long = await _export(
        db_session,
        async_client,
        "r51",
        date_from=MONDAY,
        date_to=MONDAY + timedelta(days=84),
    )
    assert too_long.status_code == 422
    reversed_range = await _export(
        db_session,
        async_client,
        "r51",
        date_from=FRIDAY,
        date_to=MONDAY,
    )
    assert reversed_range.status_code == 422
    assert len(await _export_rows(db_session, seed.organization.id)) == 1


async def test_f6_r52_concurrent_exports_return_busy_and_never_partial_bytes(
    async_client, db_session, monkeypatch
):
    seed, _ = await _base(db_session, "r52")
    monkeypatch.setattr(export_service, "EXPORT_LOCK_TIMEOUT_SECONDS", 0.05)
    assert export_service.EXPORT_LOCK_TIMEOUT_SECONDS == 0.05
    body = {"date_from": str(MONDAY), "date_to": str(FRIDAY), "mode": "classes"}

    acquired = export_service.EXPORT_LOCK.acquire(timeout=1)
    assert acquired is True
    try:
        busy_responses = await asyncio.gather(
            *(
                async_client.post(f"{API}/exports/pdf", json=body, headers=_headers("r52"))
                for _ in range(3)
            )
        )
    finally:
        export_service.EXPORT_LOCK.release()
    assert [response.status_code for response in busy_responses] == [503, 503, 503]
    for response in busy_responses:
        detail = response.json()["detail"]
        assert detail["code"] == "export_busy"
        assert detail["message"] == BUSY_MESSAGE
    assert await _export_rows(db_session, seed.organization.id) == []

    # A slow render holds the lock; the other two time out without sending half a file.
    original_render = export_service._render_pdf

    def slow_render(request):
        time_module.sleep(0.4)
        return original_render(request)

    monkeypatch.setattr(export_service, "_render_pdf", slow_render)
    responses = await asyncio.gather(
        *(
            async_client.post(f"{API}/exports/pdf", json=body, headers=_headers("r52"))
            for _ in range(3)
        )
    )
    statuses = sorted(response.status_code for response in responses)
    assert statuses[0] == 200
    assert statuses[1:] == [503, 503]
    for response in responses:
        if response.status_code == 200:
            assert response.content.startswith(b"%PDF-")
            assert _count_pages(response.content) == 2
            assert (
                response.headers["x-export-sha256"] == hashlib.sha256(response.content).hexdigest()
            )
        else:
            assert response.status_code == 503
            assert response.json()["detail"]["message"] == BUSY_MESSAGE
    rows = await _export_rows(db_session, seed.organization.id)
    assert len(rows) == 1
    assert export_service.EXPORT_LOCK_TIMEOUT_SECONDS == 0.05


def test_export_lock_default_timeout_is_twenty_seconds():
    assert export_service.EXPORT_LOCK_TIMEOUT_SECONDS_DEFAULT == 20.0
    assert export_service.EXPORT_LOCK_TIMEOUT_SECONDS == 20.0
    assert isinstance(export_service.EXPORT_LOCK, type(threading.Lock()))


async def test_f6_r53_reset_year_keeps_records_and_next_revision_is_higher(
    async_client, db_session
):
    seed, version = await _base(
        db_session,
        "r54",
        settings_enabled=True,
        lesson_day=MONDAY,
    )
    published = await async_client.post(
        f"{API}/scheduler/publication",
        json={"published_until": str(WEDNESDAY), "expected_published_until": None},
        headers=_headers("r54"),
    )
    assert published.status_code == 200, published.text
    await db_session.refresh(seed.state)
    assert seed.state.published_until == WEDNESDAY

    first = await _export(db_session, async_client, "r54", date_from=MONDAY, date_to=WEDNESDAY)
    assert first.status_code == 200, first.text
    assert first.headers["x-export-revision"] == "1"
    before_rows = await _export_rows(db_session, seed.organization.id)
    assert len(before_rows) == 1

    result = await school_year_reset_service.SchoolYearResetService(db_session).reset_year(
        seed.organization.id,
        reset_by_membership_id=seed.membership.id,
    )
    await db_session.commit()
    await db_session.refresh(seed.state)
    assert seed.state.published_until is None
    assert seed.state.active_schedule_version_id is None
    assert len(await _export_rows(db_session, seed.organization.id)) == 1

    new_version = await add_version(db_session, seed, digest="b" * 64)
    seed.state.active_schedule_version_id = str(new_version.id)
    start, end = lesson_interval(MONDAY, 10)
    await add_lesson(
        db_session,
        seed,
        new_version,
        stable_key="r54-after-reset",
        school_date=MONDAY,
        start=start,
        end=end,
    )
    await db_session.commit()

    second = await _export(db_session, async_client, "r54", date_from=MONDAY, date_to=WEDNESDAY)
    assert second.status_code == 200, second.text
    assert second.headers["x-export-revision"] == "2"
    assert second.headers["x-export-unpublished-warning"] == "1"
    rows = await _export_rows(db_session, seed.organization.id)
    assert len(rows) == 2
    assert rows[0].id == before_rows[0].id
    assert rows[0].revision_number == 1
    assert rows[1].revision_number == 2
    assert rows[1].version_id == new_version.id
    assert result.new_school_year_id == seed.year.id
    assert version.id != new_version.id


async def test_no_lessons_dates_return_422_with_message(async_client, db_session):
    seed, _ = await _base(db_session, "empty", lesson_day=None)
    response = await _export(db_session, async_client, "empty", date_from=MONDAY, date_to=FRIDAY)
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "export_no_lessons"
    assert detail["message"] == NO_LESSONS_MESSAGE
    assert await _export_rows(db_session, seed.organization.id) == []

    empty_zip = await _export(
        db_session, async_client, "empty", date_from=MONDAY, date_to=FRIDAY, mode="zip"
    )
    assert empty_zip.status_code == 422
    empty_teachers = await _export(
        db_session, async_client, "empty", date_from=MONDAY, date_to=FRIDAY, mode="teachers"
    )
    assert empty_teachers.status_code == 422
    assert await _export_rows(db_session, seed.organization.id) == []


async def test_export_schema_class_kinds():
    assert set(schemas.ExportPdfRequest.model_fields) == {
        "date_from",
        "date_to",
        "mode",
        "class_id",
        "teacher_id",
    }
    assert publication.VisibleUntil(enabled=False, published_until=None).enabled is False
