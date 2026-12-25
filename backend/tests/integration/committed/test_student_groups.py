"""S18: the student group API, the impossible groups it refuses and its fingerprint."""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import models
from app.config import settings
from app.scheduler.domain.candidate import SchedulingStrategy
from app.scheduler.infrastructure.models import SchedulerGroupLessonV1
from app.scheduler.infrastructure.snapshot import load_snapshot
from app.services import class_service, resource_removal
from app.services.scheduler_fingerprint_service import SchedulerFingerprintService
from tests._support.db_fixtures import create_org_and_user, create_teacher_profile
from tests._support.scheduler_v1 import (
    add_class_sharing_subject,
    add_version,
    lesson_interval,
    seed_generatable_school,
)

pytestmark = pytest.mark.postgresql

API = f"{settings.API_V1_STR}/student-groups"


async def _school(db_session, suffix: str) -> SimpleNamespace:
    """Classes A and B (20 students) share one subject and teacher; a second teacher is free."""
    seed = await seed_generatable_school(
        db_session, clerk_user_id=f"s18_{suffix}", clerk_org_id=f"s18_org_{suffix}"
    )
    second_class, _, second_link = await add_class_sharing_subject(
        db_session, seed, name="B", module_minutes=100
    )
    free = await create_teacher_profile(
        db_session, organization_id=seed.organization.id, name=f"Livre {suffix}"
    )
    first_link = await db_session.scalar(
        select(models.ClassSubjectLink).where(
            models.ClassSubjectLink.organization_id == seed.organization.id,
            models.ClassSubjectLink.class_id == seed.class_.id,
        )
    )
    await db_session.commit()
    return SimpleNamespace(
        seed=seed,
        org_id=seed.organization.id,
        headers={"Authorization": f"Bearer test_s18_{suffix}"},
        teacher_id=free.id,
        linked_teacher_id=seed.assignment.teacher_id,
        room_id=seed.room.id,
        subject_id=seed.subject.id,
        class_a=seed.class_.id,
        class_b=second_class.id,
        links=(first_link.id, second_link.id),
    )


def _member(class_id: int, count: int = 5, *, linked: bool = False) -> dict:
    return {"class_id": class_id, "student_count": count, "linked": linked}


def _payload(school, **fields) -> dict:
    return {
        "name": "Nível 1",
        "teacher_id": school.teacher_id,
        "room_id": school.room_id,
        "subject_id": school.subject_id,
        "weekly_minutes": 100,
        "lessons_per_day": 1,
        "classes": [_member(school.class_a), _member(school.class_b)],
        **fields,
    }


async def _create(async_client, school, **fields) -> dict:
    response = await async_client.post(API, headers=school.headers, json=_payload(school, **fields))
    assert response.status_code == 201, response.text
    return response.json()


async def _refused(async_client, school, status: int, code: str, **fields) -> dict:
    response = await async_client.post(API, headers=school.headers, json=_payload(school, **fields))
    assert response.status_code == status, response.text
    detail = response.json()["detail"]
    assert detail["code"] == code
    return detail["context"]


async def _teacher_name(db_session, teacher_id: int) -> str:
    return await db_session.scalar(
        select(models.OrganizationMembership.organization_display_name)
        .join(
            models.Teacher,
            models.Teacher.organization_membership_id == models.OrganizationMembership.id,
        )
        .where(models.Teacher.id == teacher_id)
    )


async def _join(db_session, school) -> None:
    """One joint lesson group of the shared subject for classes A and B."""
    group = models.JointLessonGroup(organization_id=school.org_id, subject_id=school.subject_id)
    db_session.add(group)
    await db_session.flush()
    await db_session.execute(
        models.joint_lesson_group_member.insert().values(
            [
                {
                    "organization_id": school.org_id,
                    "group_id": group.id,
                    "class_subject_link_id": link_id,
                }
                for link_id in school.links
            ]
        )
    )
    await db_session.commit()


def _linked(school) -> list[dict]:
    return [_member(school.class_a, linked=True), _member(school.class_b, linked=True)]


async def test_crud(async_client, db_session):
    school = await _school(db_session, "crud")

    created = await _create(
        async_client, school, name="  Nível 1 ", starts_on="2027-01-04", ends_on="2027-03-01"
    )

    assert created["name"] == "Nível 1"
    assert created["teacher"] == {
        "id": school.teacher_id,
        "name": await _teacher_name(db_session, school.teacher_id),
        "archived": False,
    }
    assert created["room"] == {"id": school.room_id, "name": "Sala", "archived": False}
    assert created["subject"] == {"id": school.subject_id, "name": "Subject", "archived": False}
    assert created["classes"] == [
        {"id": class_id, "name": name, "archived": False, "student_count": 5, "linked": False}
        for class_id, name in ((school.class_a, "A"), (school.class_b, "B"))
    ]
    assert (created["student_total"], created["weekly_minutes"], created["lessons_per_day"]) == (
        10,
        100,
        1,
    )
    assert (created["starts_on"], created["ends_on"]) == ("2027-01-04", "2027-03-01")
    assert (created["needs_confirmation"], created["confirmation_reasons"]) == (False, [])
    membership = await db_session.get(models.OrganizationMembership, school.seed.membership.id)
    assert created["created_by_name"] == membership.organization_display_name
    assert created["created_at"]

    url = f"{API}/{created['id']}"
    updated = await async_client.put(
        url,
        headers=school.headers,
        json=_payload(
            school, name="nível 1", subject_id=None, classes=[_member(school.class_b, 7)]
        ),
    )
    assert updated.status_code == 200, updated.text
    body = updated.json()
    assert (body["name"], body["subject"], body["starts_on"], body["student_total"]) == (
        "nível 1",
        None,
        None,
        7,
    )
    assert (await async_client.get(url, headers=school.headers)).json() == body
    assert (await async_client.get(API, headers=school.headers)).json() == [body]

    assert (await async_client.delete(url, headers=school.headers)).status_code == 204
    assert (await async_client.get(API, headers=school.headers)).json() == []
    assert (await async_client.get(url, headers=school.headers)).status_code == 404


@pytest.mark.parametrize(
    "fields",
    [
        {"classes": []},
        {"classes": [{"class_id": 1, "student_count": 1}] * 2},
        {"classes": [{"class_id": n, "student_count": 1} for n in range(1, 14)]},
        {"classes": [{"class_id": 1, "student_count": 0}]},
        {"classes": [{"class_id": 1, "student_count": 101}]},
        {"weekly_minutes": 52},
        {"weekly_minutes": 0},
        {"weekly_minutes": 2405},
        {"lessons_per_day": 3},
        {"name": "   "},
        {"name": "x" * 121},
        {"starts_on": "2027-02-01", "ends_on": "2027-01-01"},
    ],
)
async def test_invalid_values_are_refused_by_the_schema(async_client, db_session, fields):
    school = await _school(db_session, "schema")

    response = await async_client.post(API, headers=school.headers, json=_payload(school, **fields))

    assert response.status_code == 422, response.text


async def test_room_size_class_size_and_subject_checks(async_client, db_session):
    school = await _school(db_session, "checks")

    context = await _refused(
        async_client,
        school,
        400,
        "group_room_too_small",
        classes=[_member(school.class_a, 13), _member(school.class_b, 13)],
    )
    assert context == {"room_capacity": 25, "student_total": 26}

    context = await _refused(
        async_client,
        school,
        400,
        "group_too_many_students",
        classes=[_member(school.class_a, 21)],
    )
    assert context == {"classes": [{"id": school.class_a, "name": "A"}]}

    context = await _refused(
        async_client,
        school,
        400,
        "group_subject_missing",
        subject_id=None,
        classes=[_member(school.class_a, linked=True)],
    )
    assert context == {"classes": [{"id": school.class_a, "name": "A"}]}

    other_subject = models.Subject(
        organization_id=school.org_id,
        name="Outra",
        room_type_id=school.seed.subject.room_type_id,
    )
    db_session.add(other_subject)
    await db_session.commit()
    context = await _refused(
        async_client,
        school,
        400,
        "group_subject_missing",
        subject_id=other_subject.id,
        classes=_linked(school),
    )
    assert [row["name"] for row in context["classes"]] == ["A", "B"]


async def test_r20_linked_classes_with_the_same_teacher_are_impossible(async_client, db_session):
    school = await _school(db_session, "r20")

    context = await _refused(async_client, school, 409, "group_impossible", classes=_linked(school))

    assert context == {
        "teachers": [
            {
                "id": school.linked_teacher_id,
                "name": await _teacher_name(db_session, school.linked_teacher_id),
                "classes": [
                    {"id": school.class_a, "name": "A"},
                    {"id": school.class_b, "name": "B"},
                ],
            }
        ]
    }
    # Without the link only one of the classes has to be free: nothing is impossible.
    await _create(
        async_client,
        school,
        classes=[_member(school.class_a, linked=True), _member(school.class_b)],
    )


async def test_r20_uses_the_teacher_of_the_module_in_each_class(async_client, db_session):
    school = await _school(db_session, "module_teacher")
    own = await create_teacher_profile(db_session, organization_id=school.org_id, name="Outro")
    await db_session.execute(
        models.class_subject_module.update()
        .where(models.class_subject_module.c.class_subject_link_id == school.links[1])
        .values(teacher_id=own.id)
    )
    await db_session.commit()

    await _create(async_client, school, classes=_linked(school))


async def test_r21_classes_in_one_joint_lesson_count_as_one(async_client, db_session):
    school = await _school(db_session, "r21")
    await _join(db_session, school)

    await _create(async_client, school, classes=_linked(school))


async def test_the_group_teacher_cannot_teach_a_linked_class(async_client, db_session):
    school = await _school(db_session, "own_teacher")
    await _join(db_session, school)

    context = await _refused(
        async_client,
        school,
        409,
        "group_impossible",
        teacher_id=school.linked_teacher_id,
        classes=[_member(school.class_a, linked=True), _member(school.class_b)],
    )

    assert [(row["id"], [c["name"] for c in row["classes"]]) for row in context["teachers"]] == [
        (school.linked_teacher_id, ["A"])
    ]


async def test_r27_another_school_is_never_reachable(async_client, db_session):
    school = await _school(db_session, "r27_a")
    other = await _school(db_session, "r27_b")
    mine = await _create(async_client, school)
    theirs = await _create(async_client, other)

    for resource, fields in (
        ("teacher", {"teacher_id": other.teacher_id}),
        ("room", {"room_id": other.room_id}),
        ("subject", {"subject_id": other.subject_id}),
        ("class", {"classes": [_member(other.class_a)]}),
    ):
        body = _payload(school, name="Outro", **fields)
        for response in (
            await async_client.post(API, headers=school.headers, json=body),
            await async_client.put(f"{API}/{mine['id']}", headers=school.headers, json=body),
        ):
            assert response.status_code == 404, response.text
            assert response.json()["detail"]["code"] == "resource_not_found"
            assert response.json()["detail"]["context"] == {"resource": resource}

    url = f"{API}/{theirs['id']}"
    responses = [
        await async_client.get(url, headers=school.headers),
        await async_client.put(url, headers=school.headers, json=_payload(school, name="Outro")),
        await async_client.delete(url, headers=school.headers),
    ]
    assert [response.status_code for response in responses] == [404] * 3
    assert [r["id"] for r in (await async_client.get(API, headers=school.headers)).json()] == [
        mine["id"]
    ]
    assert (await async_client.get(url, headers=other.headers)).json() == theirs


async def test_an_archived_resource_only_stays_where_it_already_was(async_client, db_session):
    school = await _school(db_session, "archived")
    created = await _create(async_client, school)
    room = await db_session.get(models.Room, school.room_id)
    room.is_archived = True
    teacher = await db_session.get(models.Teacher, school.teacher_id)
    membership = await db_session.get(
        models.OrganizationMembership, teacher.organization_membership_id
    )
    membership.lifecycle_status = models.MembershipLifecycleStatus.archived
    await db_session.commit()

    url = f"{API}/{created['id']}"
    read = (await async_client.get(url, headers=school.headers)).json()
    assert read["confirmation_reasons"] == ["teacher_archived", "room_archived"]
    assert read["needs_confirmation"] is True
    kept = await async_client.put(url, headers=school.headers, json=_payload(school))
    assert kept.status_code == 200, kept.text
    await _refused(async_client, school, 404, "resource_not_found", name="Outro")


async def test_a_deleted_class_asks_for_confirmation_until_saved_again(async_client, db_session):
    school = await _school(db_session, "deleted_class")
    extra = models.Class(
        organization_id=school.org_id,
        name="C",
        size=20,
        start_year=2026,
        end_year=2029,
        grade_level=10,
        course_id=school.seed.course.id,
    )
    db_session.add(extra)
    await db_session.commit()
    created = await _create(
        async_client, school, classes=[_member(school.class_a), _member(extra.id)]
    )

    await db_session.delete(extra)
    await db_session.commit()

    url = f"{API}/{created['id']}"
    read = (await async_client.get(url, headers=school.headers)).json()
    assert (read["needs_confirmation"], read["confirmation_reasons"]) == (True, ["class_missing"])
    repaired = await async_client.put(
        url, headers=school.headers, json=_payload(school, classes=[_member(school.class_a)])
    )
    assert repaired.json()["needs_confirmation"] is False


async def test_removing_a_class_of_a_group_moves_the_state_version(async_client, db_session):
    school = await _school(db_session, "removed_class")
    school.year_id = school.seed.year.id
    course_id, org_id = school.seed.course.id, school.org_id
    extra = [
        models.Class(
            organization_id=org_id,
            name=name,
            size=20,
            start_year=2026,
            end_year=2029,
            grade_level=10,
            course_id=course_id,
        )
        for name in ("In", "Out")
    ]
    db_session.add_all(extra)
    await db_session.commit()
    inside, outside = (row.id for row in extra)
    await _create(async_client, school, classes=[_member(school.class_a), _member(inside)])
    before, _snapshot = await _state(db_session, school)

    await class_service.delete_class_in_course(db_session, course_id, outside, org_id)
    await db_session.commit()
    assert (await _state(db_session, school))[0] == before

    await class_service.delete_class_in_course(db_session, course_id, inside, org_id)
    await db_session.commit()
    assert (await _state(db_session, school))[0] == before + 1


async def test_duplicate_names_are_refused_without_looking_at_case(async_client, db_session):
    school = await _school(db_session, "duplicate")
    await _create(async_client, school, name="Nível 1")
    second = await _create(async_client, school, name="Nível 2")

    await _refused(async_client, school, 409, "group_name_exists", name="NÍVEL 1")
    response = await async_client.put(
        f"{API}/{second['id']}", headers=school.headers, json=_payload(school, name="nível 1")
    )
    assert response.json()["detail"]["code"] == "group_name_exists"


async def test_a_name_taken_by_a_concurrent_save_is_refused(async_client, db_session, monkeypatch):
    school = await _school(db_session, "race")
    await _create(async_client, school)

    async def missed(*args, **kwargs):
        return None

    monkeypatch.setattr("app.services.student_group_service._check_name", missed)

    await _refused(async_client, school, 409, "group_name_exists")


async def test_a_group_with_published_lessons_cannot_be_deleted(async_client, db_session):
    school = await _school(db_session, "published")
    created = await _create(async_client, school)
    version = await add_version(db_session, school.seed)
    start, end = lesson_interval(date(2026, 9, 22), 10)
    db_session.add(
        SchedulerGroupLessonV1(
            organization_id=school.org_id,
            school_year_id=school.seed.year.id,
            version_id=version.id,
            group_id=created["id"],
            stable_key="G:1",
            teacher_id=school.teacher_id,
            room_id=school.room_id,
            starts_at=start,
            ends_at=end,
        )
    )
    await db_session.commit()

    response = await async_client.delete(f"{API}/{created['id']}", headers=school.headers)

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "resource_in_use"
    assert response.json()["detail"]["context"] == {"resource": "student_group"}
    # An old lesson keeps its room even after the group moves to another one.
    assert await resource_removal.room_has_history(db_session, school.org_id, school.room_id)


async def test_a_teacher_without_the_direction_capability_gets_403(async_client, db_session):
    school = await _school(db_session, "perm")
    await create_org_and_user(
        db_session,
        clerk_user_id="s18_plain",
        email="s18_plain@test.pt",
        role="teacher",
        clerk_org_id="s18_org_perm",
    )
    await db_session.commit()
    headers = {"Authorization": "Bearer test_s18_plain"}
    body = _payload(school)

    responses = [
        await async_client.get(API, headers=headers),
        await async_client.get(f"{API}/1", headers=headers),
        await async_client.post(API, headers=headers, json=body),
        await async_client.put(f"{API}/1", headers=headers, json=body),
        await async_client.delete(f"{API}/1", headers=headers),
    ]

    assert [response.status_code for response in responses] == [403] * 5


async def _state(db_session, school) -> tuple[int, dict]:
    db_session.expire_all()
    version = await db_session.scalar(
        select(models.SchedulerSchoolYearState.scheduler_state_version).where(
            models.SchedulerSchoolYearState.organization_id == school.org_id
        )
    )
    snapshot = await SchedulerFingerprintService(db_session).generation_input_snapshot(
        school.org_id,
        school.year_id,
        models.ScheduleGenerationStrategy.COMPLETE_GENERATION,
    )
    return version, snapshot


async def test_the_engine_snapshot_holds_the_group_lessons(async_client, db_session):
    school = await _school(db_session, "engine")

    async def bundle(**chosen):
        return await load_snapshot(
            db_session,
            school.org_id,
            strategy=SchedulingStrategy.COMPLETE_GENERATION,
            now_utc=datetime(2026, 1, 1, tzinfo=UTC),
            school_year_id=school.seed.year.id,
            **chosen,
        )

    # The linked lesson keeps its room, so the group needs another one.
    room = models.Room(
        name="Sala do grupo",
        capacity=25,
        organization_id=school.org_id,
        room_type_id=school.seed.room.room_type_id,
    )
    db_session.add(room)
    await db_session.commit()
    without = await bundle()
    await _create(async_client, school, room_id=room.id, classes=_linked(school)[:1])
    planned = await bundle()

    rules = planned.snapshot.school_rules
    assert without.snapshot.school_rules is None
    assert {lesson.teacher_id for lesson in rules.group_lessons} == {school.teacher_id}
    assert rules.pins
    assert planned.digest != without.digest
    # The API reads only the digest: it skips the choice of the group hours.
    unchosen = await bundle(group_lessons=())
    assert unchosen.digest == planned.digest
    assert not unchosen.snapshot.school_rules


async def test_a_subject_window_reaches_the_hours_of_an_unlinked_group(async_client, db_session):
    school = await _school(db_session, "window")
    await _create(async_client, school, weekly_minutes=50)

    async def group_weekdays():
        bundle = await load_snapshot(
            db_session,
            school.org_id,
            strategy=SchedulingStrategy.COMPLETE_GENERATION,
            now_utc=datetime(2026, 1, 1, tzinfo=UTC),
            school_year_id=school.seed.year.id,
        )
        lessons = bundle.snapshot.school_rules.group_lessons
        weekdays = {row.school_date.weekday() for row in bundle.periods}
        return {row.period.school_date.weekday() for row in lessons}, weekdays

    chosen, weekdays = await group_weekdays()
    other = max(weekdays - chosen)
    db_session.add(
        models.SchoolRule(
            organization_id=school.org_id,
            kind="SUBJECT_WINDOW",
            strength="HARD",
            weekdays=[other],
            start_time=time(8),
            end_time=time(20),
            target_count=1,
            targets=[
                models.SchoolRuleTarget(organization_id=school.org_id, subject_id=school.subject_id)
            ],
        )
    )
    await db_session.commit()

    assert chosen and (await group_weekdays())[0] == {other}


async def test_changes_move_the_state_version_and_the_fingerprint(async_client, db_session):
    school = await _school(db_session, "fingerprint")
    school.year_id = school.seed.year.id
    version, snapshot = await _state(db_session, school)
    assert "student_groups" not in snapshot

    created = await _create(async_client, school)
    after_create, with_group = await _state(db_session, school)
    assert after_create == version + 1
    assert with_group["student_groups"]

    url = f"{API}/{created['id']}"
    await async_client.put(url, headers=school.headers, json=_payload(school, name="Outro nome"))
    after_rename, renamed = await _state(db_session, school)
    assert (after_rename, renamed) == (after_create, with_group)

    await async_client.put(url, headers=school.headers, json=_payload(school, weekly_minutes=150))
    after_change, changed = await _state(db_session, school)
    assert after_change == after_create + 1
    assert changed["student_groups"] != with_group["student_groups"]

    await async_client.delete(url, headers=school.headers)
    after_delete, deleted = await _state(db_session, school)
    assert after_delete == after_change + 1
    assert "student_groups" not in deleted
