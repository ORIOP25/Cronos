import base64
from contextlib import contextmanager
from datetime import date

from httpx import AsyncClient
from sqlalchemy import event, func, select
from sqlalchemy.engine import Engine
from sqlalchemy.ext.asyncio import AsyncSession

from app import models
from app.config import settings
from tests._support.db_fixtures import create_org_and_user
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
