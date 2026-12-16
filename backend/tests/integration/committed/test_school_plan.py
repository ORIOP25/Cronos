import base64
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, date, datetime

from httpx import AsyncClient
from sqlalchemy import event, func, select
from sqlalchemy.engine import Engine
from sqlalchemy.ext.asyncio import AsyncSession

from app import models, schemas
from app.config import settings
from app.scheduler.infrastructure.models import CurricularAssignment
from app.services import school_plan_service
from app.services.room_type_service import resolve_active_room_type
from app.services.school_plan_policy import parse_school_plan
from tests._support.db_fixtures import create_org_and_user, create_teacher_profile
from tests._support.school_workbooks import school_plan_sheets, workbook_bytes
from tests.integration.committed.test_teacher_without_account import provider_calls  # noqa: F401

API = settings.API_V1_STR
VALIDATE = f"{API}/imports/workbook/validate"
COMMIT = f"{API}/imports/workbook/commit"


def body(sheets, **answers) -> dict:
    content = base64.b64encode(workbook_bytes(sheets)).decode("ascii")
    return {
        "file": {"filename": "plano.xlsx", "content_base64": content},
        "answers": {
            "class_sizes": answers.get("class_sizes", []),
            "joint_partners": answers.get("joint_partners", []),
        },
    }


def sizes(sheets, size=24) -> list[dict]:
    codes = dict.fromkeys(f"{row[1]}{row[2]}" for row in sheets["Matrizes"][1:])
    return [{"class_code": code, "size": size} for code in codes]


async def organization_id(db_session: AsyncSession, clerk_org_id: str = "org_test_001") -> int:
    return await db_session.scalar(
        select(models.Organization.id).where(models.Organization.clerk_org_id == clerk_org_id)
    )


async def seed_year(db_session: AsyncSession, org_id: int) -> None:
    year = models.SchedulerSchoolYear(
        organization_id=org_id,
        label="2026/2027",
        start_date=date(2026, 9, 1),
        hard_end_date=date(2027, 7, 15),
        timezone="Europe/Lisbon",
    )
    db_session.add(year)
    await db_session.flush()
    db_session.add(models.SchedulerSchoolYearState(organization_id=org_id, school_year_id=year.id))
    await db_session.commit()


async def school(db_session: AsyncSession, clerk_admin_headers: dict) -> int:
    org_id = await organization_id(db_session)
    await seed_year(db_session, org_id)
    return org_id


TOUCHED = (
    models.Teacher,
    models.OrganizationMembership,
    models.Subject,
    models.Module,
    models.Class,
    models.Course,
    models.ClassSubjectLink,
    models.class_subject_module,
    models.JointLessonGroup,
    models.joint_lesson_group_member,
    models.SchoolImport,
)


async def row_counts(db_session: AsyncSession) -> list[int]:
    return [await db_session.scalar(select(func.count()).select_from(table)) for table in TOUCHED]


async def test_validate_previews_a_school_without_writing_anything(
    async_client: AsyncClient, db_session: AsyncSession, clerk_admin_headers: dict
):
    await school(db_session, clerk_admin_headers)
    sheets = school_plan_sheets(classes=2, teachers=3)
    before = await row_counts(db_session)  # F1-I06
    response = await async_client.post(VALIDATE, json=body(sheets), headers=clerk_admin_headers)
    assert response.status_code == 200
    preview = response.json()
    assert preview["kind"] == "school_plan"
    assert preview["can_commit"] is False
    assert [q["kind"] for q in preview["questions"]] == ["class_size", "class_size"]
    assert preview["change_counts"]["teacher_added"] == 3
    assert preview["change_counts"]["class_added"] == 2
    assert [c["class_code"] for c in preview["new_classes"]] == ["10ABC-G00", "10ABC-G01"]
    assert preview["counts"]["classes"] == 2 and preview["counts"]["teachers"] == 3
    assert await row_counts(db_session) == before

    answered = await async_client.post(
        VALIDATE, json=body(sheets, class_sizes=sizes(sheets)), headers=clerk_admin_headers
    )
    assert answered.json()["can_commit"] is True
    assert await row_counts(db_session) == before


async def test_a_file_that_is_not_the_school_plan_is_not_recognised(
    async_client: AsyncClient, db_session: AsyncSession, clerk_admin_headers: dict
):
    await school(db_session, clerk_admin_headers)
    response = await async_client.post(
        VALIDATE, json=body({"Outra": [["a", "b"]]}), headers=clerk_admin_headers
    )
    assert response.status_code == 200
    assert response.json()["kind"] is None and response.json()["can_commit"] is False
    assert response.json()["issues"][0]["code"] == "workbook_not_recognised"
    garbage = {"file": {"filename": "x.xlsx", "content_base64": base64.b64encode(b"nope").decode()}}
    result = await async_client.post(VALIDATE, json=garbage, headers=clerk_admin_headers)
    assert result.status_code == 200 and result.json()["issues"][0]["code"] == "not_xlsx"


async def test_a_teacher_cannot_validate_a_workbook(
    async_client: AsyncClient, clerk_teacher_headers: dict
):
    response = await async_client.post(
        VALIDATE, json=body(school_plan_sheets()), headers=clerk_teacher_headers
    )
    assert response.status_code == 403


async def test_f1_r11_deduction_of_the_joint_partner(
    async_client: AsyncClient, db_session: AsyncSession, clerk_admin_headers: dict
):
    await school(db_session, clerk_admin_headers)
    sheets = school_plan_sheets(classes=2, joint_pairs=1)
    response = await async_client.post(
        VALIDATE, json=body(sheets, class_sizes=sizes(sheets)), headers=clerk_admin_headers
    )
    preview = response.json()
    assert preview["joint_pairs"] == [
        {
            "class_code": "10ABC-G01",
            "partner_code": "10ABC-G00",
            "subject_count": 1,
            "module_count": 2,
            "source": "deduced",
        }
    ]
    assert preview["counts"]["joint_pairs"] == 1 and preview["can_commit"] is True
    minutes = {c["class_code"]: c["required_minutes"] for c in preview["new_classes"]}
    assert minutes["10ABC-G00"] == minutes["10ABC-G01"]


async def test_f1_r12_two_possible_partners_ask_and_write_nothing(
    async_client: AsyncClient, db_session: AsyncSession, clerk_admin_headers: dict
):
    await school(db_session, clerk_admin_headers)
    sheets = school_plan_sheets(classes=2, joint_pairs=1)
    sheets["Matrizes"] += [
        ["", 10, "ABC-G09", *row[3:]] for row in sheets["Matrizes"][1:] if row[2] == "ABC-G00"
    ]
    before = await row_counts(db_session)
    response = await async_client.post(
        VALIDATE, json=body(sheets, class_sizes=sizes(sheets)), headers=clerk_admin_headers
    )
    preview = response.json()
    [question] = [q for q in preview["questions"] if q["kind"] == "joint_partner"]
    assert question["class_code"] == "10ABC-G01"
    assert sorted(question["candidates"]) == ["10ABC-G00", "10ABC-G09"]
    assert preview["can_commit"] is False
    assert await row_counts(db_session) == before
    answered = await async_client.post(
        VALIDATE,
        json=body(
            sheets,
            class_sizes=sizes(sheets),
            joint_partners=[{"class_code": "10ABC-G01", "partner_code": "10ABC-G09"}],
        ),
        headers=clerk_admin_headers,
    )
    assert answered.json()["can_commit"] is True


async def test_f1_d22_annual_load_that_differs_is_a_warning_with_both_values(
    async_client: AsyncClient, db_session: AsyncSession, clerk_admin_headers: dict
):
    await school(db_session, clerk_admin_headers)
    sheets = school_plan_sheets(classes=2, teachers=2)
    sheets["DSD"][1][5] = 999
    response = await async_client.post(
        VALIDATE, json=body(sheets, class_sizes=sizes(sheets)), headers=clerk_admin_headers
    )
    preview = response.json()
    [warning] = [i for i in preview["issues"] if i["code"] == "annual_load_differs"]
    assert (
        warning["severity"] == "warning"
        and warning["field"] == "F2"
        and "999" in warning["message"]
    )
    assert preview["counts"]["load_differences"] == 1
    assert preview["can_commit"] is True


async def test_a_school_without_an_active_year_cannot_commit(
    async_client: AsyncClient, db_session: AsyncSession, clerk_admin_headers: dict
):
    sheets = school_plan_sheets()
    response = await async_client.post(
        VALIDATE, json=body(sheets, class_sizes=sizes(sheets)), headers=clerk_admin_headers
    )
    assert response.status_code == 200
    assert "school_year_required" in [i["code"] for i in response.json()["issues"]]
    assert response.json()["can_commit"] is False


async def test_two_schools_with_the_same_process_numbers_do_not_mix(
    async_client: AsyncClient, db_session: AsyncSession, clerk_admin_headers: dict
):
    org_a = await school(db_session, clerk_admin_headers)
    org_b, _ = await create_org_and_user(
        db_session,
        clerk_user_id="user_admin_other",
        email="other@test.com",
        role="admin",
        clerk_org_id="org_other_school",
    )
    await db_session.commit()
    db_session.add(
        models.SchedulerSchoolYear(
            organization_id=org_b.id,
            label="2026/2027",
            start_date=date(2026, 9, 1),
            hard_end_date=date(2027, 7, 15),
            timezone="Europe/Lisbon",
        )
    )
    await db_session.commit()
    other = {"Authorization": "Bearer test_user_admin_other"}
    sheets = school_plan_sheets(classes=2, teachers=2)
    first = await async_client.post(VALIDATE, json=body(sheets), headers=other)
    second = await async_client.post(VALIDATE, json=body(sheets), headers=clerk_admin_headers)
    assert first.json()["change_counts"]["teacher_added"] == 2
    assert second.json()["change_counts"] == first.json()["change_counts"]
    assert org_a != org_b.id


@contextmanager
def statements(db_session: AsyncSession):
    recorded: list[str] = []
    engine = Engine  # every engine: the app may not use the test session's

    def record(_connection, _cursor, statement, _parameters, _context, _many):
        recorded.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        yield recorded
    finally:
        event.remove(engine, "before_cursor_execute", record)


async def test_the_number_of_queries_does_not_grow_with_the_number_of_modules(
    async_client: AsyncClient, db_session: AsyncSession, clerk_admin_headers: dict
):
    await school(db_session, clerk_admin_headers)
    counts = []
    for classes in (2, 12):
        sheets = school_plan_sheets(classes=classes, teachers=6, subjects_per_class=4)
        with statements(db_session) as recorded:
            response = await async_client.post(
                VALIDATE, json=body(sheets), headers=clerk_admin_headers
            )
        assert response.status_code == 200
        counts.append(len(recorded))
    assert counts[0] > 5 and counts[0] == counts[1]


async def seed_school(db_session: AsyncSession, org_id: int, sheets, *, twin: bool = False) -> None:
    """A school that already holds the plan: inherited teacher and hours, one joint group."""
    plan = parse_school_plan(sheets).plan
    room_type = await resolve_active_room_type(db_session, org_id, None)
    teachers = {}
    for person in plan.teachers:
        teacher = await create_teacher_profile(db_session, organization_id=org_id, name=person.name)
        teacher.process_number = person.process_number
        teachers[person.process_number] = teacher.id
    catalogue: dict[tuple[str, str], models.Module] = {}
    subjects: dict[str, models.Subject] = {}
    abbreviations = {a.subject: a.abbreviation for a in plan.abbreviations}
    held = {(m.subject, m.code): m.minutes for m in plan.modules if m.minutes}
    for module in plan.modules:
        if module.subject not in subjects:
            subjects[module.subject] = models.Subject(
                organization_id=org_id,
                name=module.subject,
                room_type_id=room_type.id,
                external_code=abbreviations.get(module.subject),
            )
            db_session.add(subjects[module.subject])
            await db_session.flush()
        if (module.subject, module.code) not in catalogue:
            row = models.Module(
                organization_id=org_id,
                subject_id=subjects[module.subject].id,
                code=module.code,
                name=module.name,
                required_minutes=held[(module.subject, module.code)],
                order=sum(1 for k in catalogue if k[0] == module.subject),
            )
            db_session.add(row)
            await db_session.flush()
            catalogue[(module.subject, module.code)] = row
    courses: dict[str, models.Course] = {}
    classes: dict[str, models.Class] = {}
    links: dict[tuple[str, str], models.ClassSubjectLink] = {}
    for module in plan.modules:
        if module.class_code not in classes:
            course = courses.get(module.course)
            if course is None:
                course = courses[module.course] = models.Course(
                    organization_id=org_id, name=module.course, abbreviation=module.course
                )
                db_session.add(course)
                await db_session.flush()
            classes[module.class_code] = models.Class(
                organization_id=org_id,
                course_id=course.id,
                name=module.class_code,
                external_code=module.class_code,
                grade_level=module.grade,
                size=25,
                start_year=2026 - (module.grade - 10),
                end_year=2029 - (module.grade - 10),
            )
            db_session.add(classes[module.class_code])
            await db_session.flush()
            if twin:
                db_session.add(
                    models.Class(
                        organization_id=org_id,
                        course_id=course.id,
                        name=module.class_code,
                        grade_level=module.grade,
                        size=20,
                        start_year=2020,
                        end_year=2023,
                        is_archived=True,
                    )
                )
        link_key = (module.class_code, module.subject)
        if link_key not in links:
            links[link_key] = models.ClassSubjectLink(
                organization_id=org_id,
                class_id=classes[module.class_code].id,
                subject_id=subjects[module.subject].id,
                grade_level=module.grade,
                teacher_id=teachers.get(module.teacher_process),
            )
            db_session.add(links[link_key])
            await db_session.flush()
        await db_session.execute(
            models.class_subject_module.insert().values(
                organization_id=org_id,
                class_subject_link_id=links[link_key].id,
                module_id=catalogue[(module.subject, module.code)].id,
            )
        )
    groups: dict[tuple[str, frozenset[str]], list[int]] = {}
    for module in (m for m in plan.modules if not m.minutes):
        partner = next(
            m
            for m in plan.modules
            if m.grade == module.grade
            and m.minutes
            and (m.subject, m.code) == (module.subject, module.code)
        )
        key = (module.subject, frozenset({module.class_code, partner.class_code}))
        groups.setdefault(key, []).append(catalogue[(module.subject, module.code)].id)
    for (subject, members), module_ids in groups.items():
        group = models.JointLessonGroup(organization_id=org_id, subject_id=subjects[subject].id)
        db_session.add(group)
        await db_session.flush()
        await db_session.execute(
            models.joint_lesson_group_member.insert().values(
                [
                    {
                        "organization_id": org_id,
                        "group_id": group.id,
                        "class_subject_link_id": links[(c, subject)].id,
                    }
                    for c in sorted(members)
                ]
            )
        )
        await db_session.execute(
            models.joint_lesson_group_module.insert().values(
                [
                    {"organization_id": org_id, "group_id": group.id, "module_id": m}
                    for m in module_ids
                ]
            )
        )
    await db_session.commit()


async def test_a_school_that_holds_the_plan_has_no_changes(
    async_client: AsyncClient, db_session: AsyncSession, clerk_admin_headers: dict
):
    org_id = await school(db_session, clerk_admin_headers)
    sheets = school_plan_sheets(classes=4, teachers=4, joint_pairs=1)
    await seed_school(db_session, org_id, sheets, twin=True)
    response = await async_client.post(VALIDATE, json=body(sheets), headers=clerk_admin_headers)
    preview = response.json()
    assert preview["change_counts"] == {}, preview["issues"]
    assert preview["can_commit"] is True and preview["questions"] == []


async def test_another_school_with_the_same_codes_does_not_change_this_one(
    async_client: AsyncClient, db_session: AsyncSession, clerk_admin_headers: dict
):
    await school(db_session, clerk_admin_headers)
    other, _ = await create_org_and_user(
        db_session,
        clerk_user_id="user_admin_b",
        email="b@test.com",
        role="admin",
        clerk_org_id="org_school_b",
    )
    await db_session.commit()
    sheets = school_plan_sheets(classes=2, teachers=3, joint_pairs=1)
    await seed_school(db_session, other.id, sheets)
    response = await async_client.post(VALIDATE, json=body(sheets), headers=clerk_admin_headers)
    counts = response.json()["change_counts"]
    assert set(counts) <= {
        "teacher_added",
        "subject_added",
        "class_added",
        "class_subject_added",
        "module_added",
        "joint_added",
    }
    assert counts["teacher_added"] == 3 and counts["class_added"] == 2


async def test_the_query_count_of_a_seeded_school_does_not_grow_with_its_size(
    async_client: AsyncClient, db_session: AsyncSession, clerk_admin_headers: dict
):
    small = await school(db_session, clerk_admin_headers)
    big, _ = await create_org_and_user(
        db_session,
        clerk_user_id="user_admin_big",
        email="big@test.com",
        role="admin",
        clerk_org_id="org_school_big",
    )
    await db_session.commit()
    await seed_year(db_session, big.id)
    small_sheets = school_plan_sheets(classes=2, teachers=3, subjects_per_class=2)
    big_sheets = school_plan_sheets(classes=12, teachers=6, subjects_per_class=4)
    await seed_school(db_session, small, small_sheets)
    await seed_school(db_session, big.id, big_sheets)
    counts = []
    for headers, sheets in (
        (clerk_admin_headers, small_sheets),
        ({"Authorization": "Bearer test_user_admin_big"}, big_sheets),
    ):
        with statements(db_session) as recorded:
            response = await async_client.post(VALIDATE, json=body(sheets), headers=headers)
        assert response.json()["change_counts"] == {}
        counts.append(len(recorded))
    assert counts[0] > 5 and counts[0] == counts[1]


async def test_hours_cannot_go_below_the_hours_given_or_given_plus_debt(db_session: AsyncSession):
    from test_module_teacher_review_b import _module_with_debt  # given 600 each, 60 owed on M2

    seed, second = await _module_with_debt(db_session)
    org_id, grade = seed.organization.id, seed.class_.grade_level
    await db_session.execute(
        models.Module.__table__.update().where(models.Module.id == seed.module.id).values(code="M1")
    )
    await db_session.execute(
        models.Module.__table__.update().where(models.Module.id == second.id).values(code="M2")
    )
    await db_session.execute(
        models.Class.__table__.update()
        .where(models.Class.id == seed.class_.id)
        .values(external_code=f"{grade}A")
    )
    await db_session.commit()
    db_session.expire_all()  # the core updates above bypass the identity map
    template = school_plan_sheets(classes=1)

    def file(first_hours: float, second_hours: float):
        row = ["", grade, "A", "Subject"]
        return {
            "DSD": [template["DSD"][0]],
            "Matrizes": [
                template["Matrizes"][0],
                [*row, "M1", "Module", first_hours, ""],
                [*row, "M2", "Module 2", second_hours, ""],
            ],
            "Abreviaturas": [template["Abreviaturas"][0]],
        }

    def request(sheets):
        content = base64.b64encode(workbook_bytes(sheets)).decode("ascii")
        return schemas.SchoolWorkbookRequest.model_validate(
            {
                "file": {"filename": "p.xlsx", "content_base64": content},
                "answers": {"class_sizes": [], "joint_partners": []},
            }
        )

    unchanged = await school_plan_service.validate(db_session, request(file(25, 25)), org_id)
    assert [(i.code, i.message) for i in unchanged.issues if i.severity == "error"] == []
    reduced = await school_plan_service.validate(db_session, request(file(9, 10.5)), org_id)
    errors = {i.code: i for i in reduced.issues if i.severity == "error"}
    assert set(errors) == {"module_hours_below_given", "module_hours_below_debt"}
    assert reduced.can_commit is False
    assert "9 h" in errors["module_hours_below_given"].message
    assert "11 h" in errors["module_hours_below_debt"].message


async def test_a_recognised_file_with_a_parse_error_returns_its_issues_and_totals_only(
    async_client: AsyncClient, db_session: AsyncSession, clerk_admin_headers: dict
):
    await school(db_session, clerk_admin_headers)
    sheets = school_plan_sheets(classes=2, teachers=3)
    sheets["Matrizes"][1][6] = "abc"  # the hours of the first module
    response = await async_client.post(VALIDATE, json=body(sheets), headers=clerk_admin_headers)
    assert response.status_code == 200
    preview = response.json()
    assert preview["kind"] == "school_plan" and preview["can_commit"] is False
    assert preview["changes"] == [] and preview["questions"] == []
    assert preview["counts"]["classes"] == 2
    assert [i["code"] for i in preview["issues"] if i["severity"] == "error"] != []
    assert not {i["code"] for i in preview["issues"]} & {
        "teacher_added",
        "module_hours_below_given",
    }


def _doubled(sheets):
    """The same plan with twice the hours, to seed a school whose hours the file then lowers."""
    copy = {name: [list(row) for row in rows] for name, rows in sheets.items()}
    for row in copy["Matrizes"][1:]:
        row[6] = row[6] * 2
    return copy


async def test_the_queries_do_not_grow_with_the_class_subjects_that_lose_hours(
    async_client: AsyncClient, db_session: AsyncSession, clerk_admin_headers: dict
):
    small = await school(db_session, clerk_admin_headers)
    big, _ = await create_org_and_user(
        db_session,
        clerk_user_id="user_admin_floor",
        email="floor@test.com",
        role="admin",
        clerk_org_id="org_school_floor",
    )
    await db_session.commit()
    await seed_year(db_session, big.id)
    small_sheets = school_plan_sheets(classes=2, teachers=3, subjects_per_class=2)
    big_sheets = school_plan_sheets(classes=12, teachers=6, subjects_per_class=4)
    await seed_school(db_session, small, _doubled(small_sheets))
    await seed_school(db_session, big.id, _doubled(big_sheets))
    counts = []
    for headers, sheets in (
        (clerk_admin_headers, small_sheets),
        ({"Authorization": "Bearer test_user_admin_floor"}, big_sheets),
    ):
        with statements(db_session) as recorded:
            response = await async_client.post(VALIDATE, json=body(sheets), headers=headers)
        preview = response.json()
        assert preview["change_counts"]["hours_changed"] >= 4, preview["issues"]
        assert preview["can_commit"] is True
        counts.append(len(recorded))
    assert counts[0] == counts[1]


async def commit(client: AsyncClient, headers: dict, sheets, **answers):
    return await client.post(COMMIT, json=body(sheets, **answers), headers=headers)


async def count(db_session: AsyncSession, table) -> int:
    return await db_session.scalar(select(func.count()).select_from(table))


async def test_commit_saves_the_plan_and_a_second_import_changes_nothing(
    async_client: AsyncClient,
    db_session: AsyncSession,
    clerk_admin_headers: dict,
    provider_calls,  # noqa: F811
):
    org_id = await school(db_session, clerk_admin_headers)
    sheets = school_plan_sheets(classes=2, teachers=3, joint_pairs=1)
    response = await commit(async_client, clerk_admin_headers, sheets, class_sizes=sizes(sheets))
    assert response.status_code == 201, response.text
    assert response.json()["change_counts"]["teacher_added"] == 3

    # F1-R05 and F1-R30: scheduler-only teachers, no account, no invitation, no provider call.
    rows = (
        await db_session.execute(
            select(models.Teacher.process_number, models.OrganizationMembership)
            .join(
                models.OrganizationMembership,
                models.OrganizationMembership.id == models.Teacher.organization_membership_id,
            )
            .where(models.Teacher.organization_id == org_id)
        )
    ).all()
    assert len(rows) == 3
    for _, membership in rows:
        assert membership.teacher_access_mode == models.TeacherAccessMode.scheduler_only
        assert membership.account_id is None and membership.clerk_invitation_id is None
    assert provider_calls == []
    assert await count(db_session, models.Class) == 2
    assert await count(db_session, models.JointLessonGroup) == 1
    assert await count(db_session, models.SchoolImport) == 1

    events = await count(db_session, models.SchedulerStateVersionEvent)
    assignments = await count(db_session, CurricularAssignment)
    before = await row_counts(db_session)
    again = await commit(async_client, clerk_admin_headers, sheets, class_sizes=sizes(sheets))
    assert again.status_code == 201, again.text
    assert again.json()["change_counts"] == {}
    checked = await async_client.post(
        VALIDATE, json=body(sheets, class_sizes=sizes(sheets)), headers=clerk_admin_headers
    )
    assert checked.json()["change_counts"] == {}
    assert await count(db_session, models.SchedulerStateVersionEvent) == events
    assert await count(db_session, CurricularAssignment) == assignments
    after = await row_counts(db_session)
    assert after[:-1] == before[:-1] and after[-1] == before[-1] + 1  # only the record grows


async def test_the_generation_snapshot_uses_the_imported_teachers_and_one_joint_unit(
    async_client: AsyncClient, db_session: AsyncSession, clerk_admin_headers: dict
):
    from datetime import UTC, datetime, time

    from app.scheduler.domain.candidate import SchedulingStrategy
    from app.scheduler.infrastructure.snapshot import load_snapshot

    org_id = await school(db_session, clerk_admin_headers)
    room_type = await resolve_active_room_type(db_session, org_id, None)
    db_session.add(
        models.Room(organization_id=org_id, name="Sala", capacity=100, room_type_id=room_type.id)
    )
    db_session.add(
        models.Timeslot(
            organization_id=org_id, day_of_week=0, start_time=time(9, 0), end_time=time(9, 50)
        )
    )
    year = await db_session.scalar(
        select(models.SchedulerSchoolYear).where(
            models.SchedulerSchoolYear.organization_id == org_id
        )
    )
    year.preferred_end_date = date(2027, 6, 30)
    await db_session.commit()
    sheets = school_plan_sheets(classes=2, teachers=3, joint_pairs=1)
    response = await commit(async_client, clerk_admin_headers, sheets, class_sizes=sizes(sheets))
    assert response.status_code == 201, response.text
    bundle = await load_snapshot(
        db_session,
        org_id,
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        now_utc=datetime(2026, 9, 1, 8, 0, tzinfo=UTC),
        school_year_id=year.id,
    )
    imported = set(
        await db_session.scalars(
            select(models.Teacher.id).where(models.Teacher.organization_id == org_id)
        )
    )
    units = bundle.snapshot.assignments
    assert units and {u.teacher_id for u in units} <= imported
    assert [len(u.class_ids) for u in units].count(2) == 1  # one shared teaching unit


async def test_a_teacher_marked_inactive_who_has_access_stays_with_a_warning(
    async_client: AsyncClient,
    db_session: AsyncSession,
    clerk_admin_headers: dict,
    provider_calls,  # noqa: F811
):
    """F1-R30: the access is untouched, the provider is never called, one warning."""
    org_id = await school(db_session, clerk_admin_headers)
    sheets = school_plan_sheets(classes=2, teachers=3, inactive_teachers=1)
    person = sheets["DSD"][3]  # the last teacher is the inactive one
    assert person[20] != "Sim"
    teacher = await create_teacher_profile(db_session, organization_id=org_id, name=person[1])
    teacher.process_number = person[0]
    await db_session.commit()
    response = await commit(async_client, clerk_admin_headers, sheets, class_sizes=sizes(sheets))
    assert response.status_code == 201, response.text
    assert [
        w["code"] for w in response.json()["warnings"] if w["code"] == "teacher_access_kept"
    ] == ["teacher_access_kept"]
    membership = await db_session.scalar(
        select(models.OrganizationMembership)
        .join(
            models.Teacher,
            models.Teacher.organization_membership_id == models.OrganizationMembership.id,
        )
        .where(models.Teacher.id == teacher.id)
    )
    await db_session.refresh(membership)
    assert membership.lifecycle_status == models.MembershipLifecycleStatus.active
    assert provider_calls == []


async def credit_given(db_session, org_id, class_code, module_code, minutes) -> tuple[int, int]:
    """Credit minutes given on one module of a class; returns (assignment id, module id)."""
    from app.scheduler.domain.demand import ExecutionEntry, ModuleCredit
    from app.scheduler.infrastructure.progress import record_execution

    class_id = await db_session.scalar(
        select(models.Class.id).where(models.Class.external_code == class_code)
    )
    module = await db_session.scalar(select(models.Module).where(models.Module.code == module_code))
    assignment = await db_session.scalar(
        select(CurricularAssignment).where(
            CurricularAssignment.class_id == class_id,
            CurricularAssignment.subject_id == module.subject_id,
        )
    )
    membership_id = await db_session.scalar(
        select(models.OrganizationMembership.id).where(
            models.OrganizationMembership.organization_id == org_id,
            models.OrganizationMembership.can_admin.is_(True),
        )
    )
    year_id = assignment.school_year_id
    await record_execution(
        db_session,
        org_id,
        year_id,
        assignment.id,
        ExecutionEntry(
            f"given:{module_code}",
            1,
            membership_id,
            "given",
            (ModuleCredit(module.id, minutes),),
            recorded_at=datetime(2026, 9, 1, 8, 0, tzinfo=UTC),
        ),
        planning_relevant=True,
    )
    await db_session.commit()
    return assignment.id, module.id


async def requirement_of(db_session, org_id, assignment_id, module_id):
    from app.scheduler.infrastructure.progress import load_planning_requirements

    planning, executed = await load_planning_requirements(db_session, org_id, [assignment_id])
    required = {r.module_id: r.required_minutes for r in planning.get(assignment_id, ())}
    return required.get(module_id), executed.get(assignment_id, {}).get(module_id)


def without_module(sheets, class_code, module_code):
    copy = {name: [list(row) for row in rows] for name, rows in sheets.items()}
    copy["Matrizes"] = [copy["Matrizes"][0]] + [
        row
        for row in copy["Matrizes"][1:]
        if not (f"{row[1]}{row[2]}" == class_code and row[4] == module_code)
    ]
    return copy


async def test_a_module_the_new_file_drops_closes_at_its_given_hours(
    async_client: AsyncClient, db_session: AsyncSession, clerk_admin_headers: dict
):
    """F1-R13: the module leaves the class but its given hours stay and close it."""
    org_id = await school(db_session, clerk_admin_headers)
    sheets = school_plan_sheets(classes=2, teachers=3)
    first = await commit(async_client, clerk_admin_headers, sheets, class_sizes=sizes(sheets))
    assert first.status_code == 201, first.text
    assignment_id, module_id = await credit_given(db_session, org_id, "10ABC-G00", "001", 30)

    smaller = without_module(sheets, "10ABC-G00", "001")
    second = await commit(async_client, clerk_admin_headers, smaller)
    assert second.status_code == 201, second.text
    assert second.json()["change_counts"]["module_removed"] == 1
    selected = await db_session.scalars(
        select(models.class_subject_module.c.module_id)
        .join(
            models.ClassSubjectLink,
            models.ClassSubjectLink.id == models.class_subject_module.c.class_subject_link_id,
        )
        .join(models.Class, models.Class.id == models.ClassSubjectLink.class_id)
        .where(models.Class.external_code == "10ABC-G00")
    )
    assert module_id not in set(selected)
    assert await requirement_of(db_session, org_id, assignment_id, module_id) == (30, 30)


async def test_a_module_moved_to_another_teacher_keeps_the_hours_given_by_the_old_one(
    async_client: AsyncClient, db_session: AsyncSession, clerk_admin_headers: dict
):
    org_id = await school(db_session, clerk_admin_headers)
    sheets = school_plan_sheets(classes=2, teachers=3)
    await commit(async_client, clerk_admin_headers, sheets, class_sizes=sizes(sheets))
    old_assignment, module_id = await credit_given(db_session, org_id, "10ABC-G00", "001", 30)

    moved = {name: [list(row) for row in rows] for name, rows in sheets.items()}
    row = next(r for r in moved["Matrizes"][1:] if f"{r[1]}{r[2]}" == "10ABC-G00" and r[4] == "001")
    new_name = next(t[1] for t in moved["DSD"][1:] if t[1] != row[7])
    row[7] = new_name
    response = await commit(async_client, clerk_admin_headers, moved)
    assert response.status_code == 201, response.text
    assert response.json()["change_counts"]["teacher_changed"] == 1
    assert await requirement_of(db_session, org_id, old_assignment, module_id) == (30, 30)


async def test_a_failure_in_the_middle_of_the_commit_writes_nothing(
    async_client: AsyncClient,
    db_session: AsyncSession,
    clerk_admin_headers: dict,
    monkeypatch,
):
    """F1-I03: all or nothing."""
    from app.core.exceptions import AppError
    from app.services import school_plan_writer

    await school(db_session, clerk_admin_headers)
    sheets = school_plan_sheets(classes=2, teachers=3, joint_pairs=1)

    async def broken(*args, **kwargs):
        raise AppError(kind="conflict", code="boom", detail="falha de teste")

    monkeypatch.setattr(school_plan_writer, "_write_joint", broken)
    before = await row_counts(db_session)
    response = await commit(async_client, clerk_admin_headers, sheets, class_sizes=sizes(sheets))
    assert response.status_code == 409
    assert await row_counts(db_session) == before


async def test_a_commit_that_cannot_be_saved_answers_with_the_preview(
    async_client: AsyncClient, db_session: AsyncSession, clerk_admin_headers: dict
):
    await school(db_session, clerk_admin_headers)
    sheets = school_plan_sheets(classes=2, teachers=3)
    before = await row_counts(db_session)
    response = await commit(async_client, clerk_admin_headers, sheets)  # sizes unanswered
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["context"]["can_commit"] is False
    assert [q["kind"] for q in detail["context"]["questions"]] == ["class_size", "class_size"]
    assert await row_counts(db_session) == before


async def test_only_an_admin_can_commit(
    async_client: AsyncClient, db_session: AsyncSession, clerk_teacher_headers: dict
):
    response = await commit(async_client, clerk_teacher_headers, school_plan_sheets())
    assert response.status_code == 403


async def test_the_real_scale_plan_commits_within_thirty_seconds_and_a_second_run_changes_nothing(
    async_client: AsyncClient,
    db_session: AsyncSession,
    clerk_admin_headers: dict,
    provider_calls,  # noqa: F811
):
    import time

    from tests._support.school_workbooks import real_scale_sheets

    await school(db_session, clerk_admin_headers)
    sheets = real_scale_sheets()
    answers = {"class_sizes": sizes(sheets)}
    started = time.perf_counter()
    with statements(db_session) as recorded:
        response = await commit(async_client, clerk_admin_headers, sheets, **answers)
    elapsed = time.perf_counter() - started
    print(f"REAL_SCALE_COMMIT seconds={elapsed:.1f} statements={len(recorded)}")
    assert response.status_code == 201, response.text[:500]
    assert elapsed < 30
    assert provider_calls == []
    again = await commit(async_client, clerk_admin_headers, sheets, **answers)
    assert again.status_code == 201 and again.json()["change_counts"] == {}


def joint_sheets(pattern: dict[int, str], *, drop: tuple[int, ...] = ()):
    """Four grade-10 classes with two subjects; subject 00 is the joint one.

    ``pattern`` gives each class "full" or "zero" hours on subject 00; ``drop`` lists the
    classes without that subject.
    """
    sheets = school_plan_sheets(classes=4, teachers=3, subjects_per_class=2, modules_per_subject=2)
    rows = []
    for row in sheets["Matrizes"][1:]:
        index = int(row[2][-2:])
        subject = row[4][:2]
        row[1], row[3], row[7] = 10, f"Disciplina {subject}", f"Professor 00{int(subject)}"
        if subject == "00":
            if index in drop:
                continue
            row[6] = 0 if pattern[index] == "zero" else 6.0 + int(row[4][2]) * 1.5
        rows.append(row)
    sheets["Matrizes"] = [sheets["Matrizes"][0], *rows]
    sheets["Abreviaturas"] = [
        sheets["Abreviaturas"][0],
        ["", "Disciplina 00", "AB000"],
        ["", "Disciplina 01", "AB001"],
    ]
    return sheets


def partners(**pairs: str) -> list[dict]:
    return [{"class_code": f"10ABC-{k}", "partner_code": f"10ABC-{v}"} for k, v in pairs.items()]


async def joint_groups_of(db_session: AsyncSession) -> list[tuple[str, ...]]:
    db_session.expire_all()
    rows = (
        await db_session.execute(
            select(models.joint_lesson_group_member.c.group_id, models.Class.external_code)
            .join(
                models.ClassSubjectLink,
                models.ClassSubjectLink.id
                == models.joint_lesson_group_member.c.class_subject_link_id,
            )
            .join(models.Class, models.Class.id == models.ClassSubjectLink.class_id)
        )
    ).all()
    groups: dict[int, list[str]] = {}
    for group_id, code in rows:
        groups.setdefault(group_id, []).append(code[-3:])
    return sorted(tuple(sorted(g)) for g in groups.values())


async def test_an_import_that_swaps_merges_splits_and_ends_joint_groups_with_given_hours(
    async_client: AsyncClient, db_session: AsyncSession, clerk_admin_headers: dict
):
    """The file is the truth: the lessons given stay per class and J19 does not block it."""
    org_id = await school(db_session, clerk_admin_headers)
    pairs = {0: "full", 1: "zero", 2: "full", 3: "zero"}
    first = joint_sheets(pairs)
    response = await commit(
        async_client,
        clerk_admin_headers,
        first,
        class_sizes=sizes(first),
        joint_partners=partners(G01="G00", G03="G02"),
    )
    assert response.status_code == 201, response.text
    assert await joint_groups_of(db_session) == [("G00", "G01"), ("G02", "G03")]
    given = [
        await credit_given(db_session, org_id, "10ABC-G00", "000", 30),
        await credit_given(db_session, org_id, "10ABC-G03", "001", 30),
    ]

    steps = [
        (  # item 1: both school groups are reused by different file groups
            joint_sheets({0: "full", 1: "full", 2: "zero", 3: "zero"}),
            partners(G02="G00", G03="G01"),
            [("G00", "G02"), ("G01", "G03")],
        ),
        (  # merge
            joint_sheets({0: "full", 1: "zero", 2: "zero", 3: "zero"}),
            [],
            [("G00", "G01", "G02", "G03")],
        ),
        (  # split
            joint_sheets(pairs),
            partners(G01="G00", G03="G02"),
            [("G00", "G01"), ("G02", "G03")],
        ),
        (  # one class leaves the group: the other two keep it
            joint_sheets({0: "full", 1: "zero", 2: "full", 3: "full"}, drop=(2,)),
            [],
            [("G00", "G01")],
        ),
        (  # end
            joint_sheets({n: "full" for n in range(4)}),
            [],
            [],
        ),
    ]
    for sheets, answers, expected in steps:
        validated = await async_client.post(
            VALIDATE, json=body(sheets, joint_partners=answers), headers=clerk_admin_headers
        )
        assert validated.json()["can_commit"] is True, validated.text
        response = await commit(async_client, clerk_admin_headers, sheets, joint_partners=answers)
        assert response.status_code == 201, response.text
        assert await joint_groups_of(db_session) == expected
    for assignment_id, module_id in given:
        assert (await requirement_of(db_session, org_id, assignment_id, module_id))[1] == 30


async def test_a_group_whose_classes_all_drop_the_subject_ends_without_a_conflict(
    async_client: AsyncClient, db_session: AsyncSession, clerk_admin_headers: dict
):
    org_id = await school(db_session, clerk_admin_headers)
    first = joint_sheets({0: "full", 1: "zero", 2: "full", 3: "full"})
    answers = {"class_sizes": sizes(first), "joint_partners": partners(G01="G00")}
    assert (await commit(async_client, clerk_admin_headers, first, **answers)).status_code == 201
    await credit_given(db_session, org_id, "10ABC-G00", "000", 30)
    smaller = joint_sheets({2: "full", 3: "full"}, drop=(0, 1))
    preview = await async_client.post(VALIDATE, json=body(smaller), headers=clerk_admin_headers)
    assert preview.json()["can_commit"] is True
    assert preview.json()["change_counts"]["joint_changed"] == 1
    response = await commit(async_client, clerk_admin_headers, smaller)
    assert response.status_code == 201, response.text
    assert await joint_groups_of(db_session) == []


async def test_a_new_module_takes_a_free_order_when_the_catalogue_has_uncoded_modules(
    async_client: AsyncClient, db_session: AsyncSession, clerk_admin_headers: dict
):
    org_id = await school(db_session, clerk_admin_headers)
    room_type = await resolve_active_room_type(db_session, org_id, None)
    subject = models.Subject(
        organization_id=org_id, name="Disciplina 00", room_type_id=room_type.id
    )
    db_session.add(subject)
    await db_session.flush()
    for order in (0, 1):
        db_session.add(
            models.Module(
                organization_id=org_id,
                subject_id=subject.id,
                name=f"Antigo {order}",
                code="090" if order else None,  # an uncoded module and a coded one
                required_minutes=300,
                order=order,
            )
        )
    db_session.add(
        models.Module(
            organization_id=org_id,
            subject_id=subject.id,
            name="Duplicado",
            code="090",  # the same code twice, neither used by the file
            required_minutes=300,
            order=2,
        )
    )
    await db_session.commit()
    sheets = school_plan_sheets(classes=2, teachers=3, subjects_per_class=1)
    response = await commit(async_client, clerk_admin_headers, sheets, class_sizes=sizes(sheets))
    assert response.status_code == 201, response.text
    orders = (
        await db_session.scalars(
            select(models.Module.order).where(models.Module.subject_id == subject.id)
        )
    ).all()
    assert len(orders) == 5 and len(set(orders)) == 5  # three old, two new


async def test_a_class_that_moved_up_a_grade_keeps_its_old_links_and_gets_links_at_its_grade(
    async_client: AsyncClient, db_session: AsyncSession, clerk_admin_headers: dict
):
    org_id = await school(db_session, clerk_admin_headers)
    sheets = school_plan_sheets(classes=2, teachers=3, subjects_per_class=1)
    await commit(async_client, clerk_admin_headers, sheets, class_sizes=sizes(sheets))
    group = await db_session.scalar(select(models.Class).where(models.Class.name == "10ABC-G00"))
    link = await db_session.scalar(
        select(models.ClassSubjectLink).where(models.ClassSubjectLink.class_id == group.id)
    )
    group.grade_level = 11
    link.grade_level = 11
    older = models.ClassSubjectLink(
        organization_id=org_id,
        class_id=group.id,
        subject_id=link.subject_id,
        grade_level=10,
        teacher_id=link.teacher_id,
    )
    db_session.add(older)
    await db_session.flush()
    old_id, old_teacher, class_id = older.id, older.teacher_id, group.id
    await db_session.commit()
    changed = school_plan_sheets(classes=2, teachers=3, subjects_per_class=2)
    row = next(
        r for r in changed["Matrizes"][1:] if f"{r[1]}{r[2]}" == "10ABC-G00" and r[4] == "000"
    )
    row[7] = next(t[1] for t in changed["DSD"][1:] if t[1] != row[7])
    response = await commit(async_client, clerk_admin_headers, changed)
    assert response.status_code == 201, response.text
    assert response.json()["change_counts"]["teacher_changed"] == 1
    db_session.expire_all()
    grades = (
        await db_session.execute(
            select(models.ClassSubjectLink.id, models.ClassSubjectLink.grade_level).where(
                models.ClassSubjectLink.class_id == class_id
            )
        )
    ).all()
    assert sorted(g for _, g in grades) == [10, 11, 11]  # the new subject is at the class grade
    assert (
        await db_session.scalar(
            select(models.ClassSubjectLink.teacher_id).where(models.ClassSubjectLink.id == old_id)
        )
        == old_teacher
    )
    assert (
        await db_session.scalar(
            select(func.count())
            .select_from(models.class_subject_module)
            .where(models.class_subject_module.c.class_subject_link_id == old_id)
        )
        == 0
    )  # the old link was never rewritten


async def test_a_subject_added_to_an_existing_class_is_linked_to_its_course(
    async_client: AsyncClient, db_session: AsyncSession, clerk_admin_headers: dict
):
    await school(db_session, clerk_admin_headers)
    one = school_plan_sheets(classes=2, teachers=3, subjects_per_class=1)
    await commit(async_client, clerk_admin_headers, one, class_sizes=sizes(one))
    two = school_plan_sheets(classes=2, teachers=3, subjects_per_class=2)
    response = await commit(async_client, clerk_admin_headers, two)
    assert response.status_code == 201, response.text
    linked = await db_session.scalar(select(func.count()).select_from(models.course_subject_link))
    assert linked == 2  # the one course now has both subjects


async def test_a_file_that_only_changes_codes_does_not_touch_the_planning_state(
    async_client: AsyncClient, db_session: AsyncSession, clerk_admin_headers: dict
):
    await school(db_session, clerk_admin_headers)
    sheets = school_plan_sheets(classes=2, teachers=3)
    await commit(async_client, clerk_admin_headers, sheets, class_sizes=sizes(sheets))
    await db_session.execute(models.Class.__table__.update().values(external_code=None))
    await db_session.commit()
    events = await count(db_session, models.SchedulerStateVersionEvent)
    response = await commit(async_client, clerk_admin_headers, sheets)
    assert response.status_code == 201, response.text
    assert set(response.json()["change_counts"]) == {"code_changed"}
    assert await count(db_session, models.SchedulerStateVersionEvent) == events
    assert await count(db_session, models.SchoolImport) == 2


async def test_the_archive_is_refused_by_the_database_when_the_teacher_has_an_account(
    async_client: AsyncClient,
    db_session: AsyncSession,
    clerk_admin_headers: dict,
    monkeypatch,
    provider_calls,  # noqa: F811
):
    """A stale read must not archive a teacher who gained access: the update guards itself."""
    org_id = await school(db_session, clerk_admin_headers)
    sheets = school_plan_sheets(classes=2, teachers=3, inactive_teachers=1)
    person = sheets["DSD"][3]
    teacher = await create_teacher_profile(db_session, organization_id=org_id, name=person[1])
    teacher.process_number = person[0]
    await db_session.commit()
    real = school_plan_service.load_state

    async def stale(*args, **kwargs):
        state = await real(*args, **kwargs)
        return replace(state, teachers=tuple(replace(t, has_access=False) for t in state.teachers))

    monkeypatch.setattr(school_plan_service, "load_state", stale)
    response = await commit(async_client, clerk_admin_headers, sheets, class_sizes=sizes(sheets))
    assert response.status_code == 201, response.text
    assert "teacher_access_kept" in [w["code"] for w in response.json()["warnings"]]
    membership = await db_session.scalar(
        select(models.OrganizationMembership)
        .join(
            models.Teacher,
            models.Teacher.organization_membership_id == models.OrganizationMembership.id,
        )
        .where(models.Teacher.id == teacher.id)
    )
    await db_session.refresh(membership)
    assert membership.lifecycle_status == models.MembershipLifecycleStatus.active
