import base64
from contextlib import contextmanager
from datetime import date

from httpx import AsyncClient
from sqlalchemy import event, func, select
from sqlalchemy.engine import Engine
from sqlalchemy.ext.asyncio import AsyncSession

from app import models, schemas
from app.config import settings
from app.services import school_plan_service
from app.services.room_type_service import resolve_active_room_type
from app.services.school_plan_policy import parse_school_plan
from tests._support.db_fixtures import create_org_and_user, create_teacher_profile
from tests._support.school_workbooks import school_plan_sheets, workbook_bytes

API = settings.API_V1_STR
VALIDATE = f"{API}/imports/workbook/validate"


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
