"""Schema, constraint, cascade, RLS, privacy and DSD tests for S14.

Covers migration 0019 (roles, meetings, directors), F3-R32, W24 and W26.
"""

import base64
from datetime import date, time

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, func, inspect, select, text
from sqlalchemy.exc import IntegrityError

from alembic import command
from app import models, schemas
from app.config import settings
from app.services import foundation_service
from scripts import audit_database_integrity, audit_triggers
from scripts.privacy import PRIVACY_TABLES, validate_privacy_table_registry
from tests._support.db_fixtures import (
    _alembic_config,
    create_org_and_user,
    create_teacher_profile,
    sync_test_engine,
    test_engine,
)
from tests._support.school_workbooks import school_plan_sheets, workbook_bytes

pytestmark = pytest.mark.postgresql

API = settings.API_V1_STR
COMMIT = f"{API}/imports/workbook/commit"
PREVIOUS_REVISION = "0018_school_buildings"
ROLE_TABLES = (
    "school_role_type",
    "teacher_role",
    "teacher_role_slot",
    "school_meeting",
    "school_meeting_teacher",
)
DEFAULT_ROLES = [
    ("Direção de turma", "DT", True, 0, False),
    ("Direção de curso", "DC", True, 1, False),
    ("Direção", "DIRECAO", True, 2, False),
    ("Outros", "OUTROS", True, 3, False),
]


# ============================================================
# PYDANTIC SCHEMAS
# ============================================================
def test_schema_exposes_role_settings_directors_and_validates_commands():
    grid_read = schemas.OrganizationGridSettingsRead(id=1, organization_id=2)
    assert (grid_read.role_weeks_per_year, grid_read.role_margin_percent) == (40, 50)
    assert "director_teacher_id" in schemas.ClassRead.model_fields
    assert "director_teacher_id" in schemas.CourseRead.model_fields
    for schema in (schemas.ClassUpdateInCourse, schemas.CourseUpdate):
        assert schema(director_teacher_id=1).director_teacher_id == 1
        assert schema(director_teacher_id=None).model_fields_set == {"director_teacher_id"}
        with pytest.raises(ValueError):
            schema(director_teacher_id=0)
    assert "role_weeks_per_year" not in schemas.OrganizationGridSettingsUpsert.model_fields

    with pytest.raises(ValueError):
        schemas.TeacherRoleCreate(role_type_id=1, annual_minutes=0)
    with pytest.raises(ValueError):
        schemas.TeacherRoleSlotWrite(timeslot_id=1, week=3)
    with pytest.raises(ValueError):
        schemas.SchoolMeetingCreate(
            title="Reunião",
            date=date(2026, 9, 1),
            start_time=time(10, 0),
            end_time=time(9, 0),
            participant_mode="ALL",
        )
    for teacher_ids in ([1, 1], [0], [-1]):
        with pytest.raises(ValueError):
            schemas.SchoolMeetingCreate(
                title="Reunião",
                date=date(2026, 9, 1),
                start_time=time(9, 0),
                end_time=time(10, 0),
                participant_mode="LISTED",
                teacher_ids=teacher_ids,
            )
    with pytest.raises(ValueError):
        schemas.SchoolMeetingUpdate(teacher_ids=[0])


# ============================================================
# MIGRATION 0019
# ============================================================
def _seed_0018_organization(connection, marker: str) -> int:
    org_id = connection.execute(
        text(
            "INSERT INTO public.organization(name, clerk_org_id, plan_status) "
            "VALUES (:n, :c, 'active') RETURNING id"
        ),
        {"n": f"Roles {marker}", "c": f"org-roles-{marker}"},
    ).scalar_one()
    connection.execute(
        text("INSERT INTO public.organization_grid_settings(organization_id) VALUES (:o)"),
        {"o": org_id},
    )
    return org_id


def test_migration_0019_seeds_default_role_types_and_role_settings(clean_database):
    config = _alembic_config()
    command.downgrade(config, PREVIOUS_REVISION)
    try:
        with sync_test_engine.begin() as connection:
            org_ids = [
                _seed_0018_organization(connection, "first"),
                _seed_0018_organization(connection, "second"),
            ]
        command.upgrade(config, "head")
        with sync_test_engine.connect() as connection:
            for org_id in org_ids:
                roles = [
                    tuple(row)
                    for row in connection.execute(
                        text(
                            "SELECT name, code, is_system, sort_order, is_archived "
                            "FROM public.school_role_type WHERE organization_id = :o "
                            "ORDER BY sort_order, id"
                        ),
                        {"o": org_id},
                    ).all()
                ]
                assert roles == DEFAULT_ROLES
                grid = connection.execute(
                    text(
                        "SELECT role_weeks_per_year, role_margin_percent "
                        "FROM public.organization_grid_settings WHERE organization_id = :o"
                    ),
                    {"o": org_id},
                ).one()
                assert tuple(grid) == (40, 50)
            flags = {
                table: tuple(
                    connection.execute(
                        text(
                            "SELECT relrowsecurity, relforcerowsecurity FROM pg_class "
                            "WHERE relnamespace = 'public'::regnamespace AND relname = :t"
                        ),
                        {"t": table},
                    ).one()
                )
                for table in ROLE_TABLES
            }
            policies = sorted(
                tuple(row)
                for row in connection.execute(
                    text(
                        "SELECT tablename, policyname FROM pg_policies "
                        "WHERE schemaname = 'public' AND tablename = ANY(:tables)"
                    ),
                    {"tables": list(ROLE_TABLES)},
                ).all()
            )
        assert flags == {table: (True, True) for table in ROLE_TABLES}
        assert policies == [(table, "tenant_isolation") for table in sorted(ROLE_TABLES)]
    finally:
        command.upgrade(config, "head")


def test_migration_0019_downgrades_and_upgrades_cleanly(clean_database):
    config = _alembic_config()
    command.downgrade(config, PREVIOUS_REVISION)
    try:
        with sync_test_engine.begin() as connection:
            org_id = _seed_0018_organization(connection, "roundtrip")
        command.upgrade(config, "head")
        command.downgrade(config, PREVIOUS_REVISION)
        with sync_test_engine.connect() as connection:
            inspector = inspect(connection)
            tables = set(inspector.get_table_names(schema="public"))
            assert not tables.intersection(ROLE_TABLES)
            class_columns = {c["name"] for c in inspector.get_columns("class", schema="public")}
            course_columns = {c["name"] for c in inspector.get_columns("course", schema="public")}
            grid_columns = {
                c["name"]
                for c in inspector.get_columns("organization_grid_settings", schema="public")
            }
        assert "director_teacher_id" not in class_columns
        assert "director_teacher_id" not in course_columns
        assert {"role_weeks_per_year", "role_margin_percent"}.isdisjoint(grid_columns)
        command.upgrade(config, "head")
        with sync_test_engine.connect() as connection:
            count = connection.execute(
                text("SELECT count(*) FROM public.school_role_type WHERE organization_id = :o"),
                {"o": org_id},
            ).scalar_one()
            assert count == 4
    finally:
        command.upgrade(config, "head")


def test_models_match_the_migrated_schema(clean_database):
    config = _alembic_config()
    command.upgrade(config, "head")
    command.check(config)


# ============================================================
# DEFAULTS AND CHECK CONSTRAINTS
# ============================================================
async def test_default_role_types_helper_is_idempotent_and_keeps_custom_types(
    clean_database, db_session
):
    org, _ = await create_org_and_user(
        db_session,
        clerk_user_id="user_role_defaults",
        clerk_org_id="org_role_defaults",
        email="role_defaults@test.com",
    )
    db_session.add(
        models.SchoolRoleType(
            organization_id=org.id, name="Coordenação", code="COORD", sort_order=9
        )
    )
    await db_session.flush()
    await foundation_service.ensure_default_role_types(db_session, org.id)
    await foundation_service.ensure_default_role_types(db_session, org.id)
    await db_session.commit()

    rows = (
        await db_session.execute(
            select(
                models.SchoolRoleType.code,
                models.SchoolRoleType.is_system,
            ).where(models.SchoolRoleType.organization_id == org.id)
        )
    ).all()
    assert sorted(rows) == [
        ("COORD", False),
        ("DC", True),
        ("DIRECAO", True),
        ("DT", True),
        ("OUTROS", True),
    ]


async def _rejected(db_session, row) -> None:
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(row)
            await db_session.flush()


async def test_role_and_meeting_check_constraints_are_enforced(clean_database, db_session):
    org, _ = await create_org_and_user(
        db_session,
        clerk_user_id="user_role_checks",
        clerk_org_id="org_role_checks",
        email="role_checks@test.com",
    )
    teacher = await create_teacher_profile(
        db_session, organization_id=org.id, name="Professor Checks"
    )
    await foundation_service.ensure_default_role_types(db_session, org.id)
    role_type = await db_session.scalar(
        select(models.SchoolRoleType).where(
            models.SchoolRoleType.organization_id == org.id,
            models.SchoolRoleType.code == "DT",
        )
    )
    timeslot = models.Timeslot(
        organization_id=org.id, day_of_week=0, start_time=time(9), end_time=time(10)
    )
    db_session.add(timeslot)
    await db_session.flush()
    role = models.TeacherRole(
        organization_id=org.id,
        teacher_id=teacher.id,
        role_type_id=role_type.id,
        annual_minutes=60,
    )
    db_session.add(role)
    await db_session.flush()
    meeting = models.SchoolMeeting(
        organization_id=org.id,
        title="Reunião válida",
        date=date(2026, 9, 1),
        start_time=time(9),
        end_time=time(10),
        participant_mode="ALL",
    )
    db_session.add(meeting)
    await db_session.flush()
    await db_session.commit()

    await _rejected(
        db_session, models.OrganizationGridSettings(organization_id=org.id, role_weeks_per_year=0)
    )
    await _rejected(
        db_session,
        models.OrganizationGridSettings(organization_id=org.id, role_margin_percent=101),
    )
    await _rejected(
        db_session,
        models.OrganizationGridSettings(organization_id=org.id, role_margin_percent=-1),
    )
    await _rejected(
        db_session,
        models.TeacherRole(
            organization_id=org.id,
            teacher_id=teacher.id,
            role_type_id=role_type.id,
            annual_minutes=0,
        ),
    )
    await _rejected(
        db_session,
        models.TeacherRole(
            organization_id=org.id,
            teacher_id=teacher.id,
            role_type_id=role_type.id,
            annual_minutes=60,
            source="outro",
        ),
    )
    await _rejected(
        db_session,
        models.TeacherRoleSlot(
            organization_id=org.id,
            teacher_role_id=role.id,
            timeslot_id=timeslot.id,
            week=3,
        ),
    )
    await _rejected(
        db_session,
        models.SchoolMeeting(
            organization_id=org.id,
            title="Modo inválido",
            date=date(2026, 9, 2),
            start_time=time(9),
            end_time=time(10),
            participant_mode="SOME",
        ),
    )
    await _rejected(
        db_session,
        models.SchoolMeeting(
            organization_id=org.id,
            title="Horas trocadas",
            date=date(2026, 9, 2),
            start_time=time(10),
            end_time=time(9),
            participant_mode="ALL",
        ),
    )


# ============================================================
# F3-R32 AND COMPOSITE FOREIGN KEYS
# ============================================================
async def _org_with_two_teachers(db_session, suffix: str):
    org, _ = await create_org_and_user(
        db_session,
        clerk_user_id=f"user_{suffix}",
        clerk_org_id=f"org_{suffix}",
        email=f"{suffix}@test.com",
    )
    first = await create_teacher_profile(
        db_session, organization_id=org.id, name=f"Professor {suffix} A"
    )
    second = await create_teacher_profile(
        db_session, organization_id=org.id, name=f"Professor {suffix} B"
    )
    await foundation_service.ensure_default_role_types(db_session, org.id)
    await db_session.flush()
    role_type = await db_session.scalar(
        select(models.SchoolRoleType).where(
            models.SchoolRoleType.organization_id == org.id,
            models.SchoolRoleType.code == "DT",
        )
    )
    building = await db_session.scalar(
        select(models.SchoolBuilding).where(models.SchoolBuilding.organization_id == org.id)
    )
    return org, first, second, role_type, building


async def test_f3_r32_removing_a_director_clears_director_and_cascades_role_and_meeting_links(
    clean_database, db_session
):
    org, teacher, other, role_type, building = await _org_with_two_teachers(
        db_session, "r32_director"
    )
    course = models.Course(
        organization_id=org.id,
        name="Curso Direção",
        abbreviation="CDIR",
        director_teacher_id=teacher.id,
    )
    db_session.add(course)
    await db_session.flush()
    school_class = models.Class(
        organization_id=org.id,
        name="10DIR",
        size=20,
        start_year=2026,
        end_year=2029,
        grade_level=10,
        course_id=course.id,
        building_id=building.id,
        director_teacher_id=teacher.id,
    )
    timeslot = models.Timeslot(
        organization_id=org.id, day_of_week=0, start_time=time(9), end_time=time(10)
    )
    db_session.add_all([school_class, timeslot])
    await db_session.flush()
    role = models.TeacherRole(
        organization_id=org.id,
        teacher_id=teacher.id,
        role_type_id=role_type.id,
        annual_minutes=4800,
        protected=True,
        class_id=school_class.id,
        course_id=course.id,
    )
    meeting = models.SchoolMeeting(
        organization_id=org.id,
        title="Reunião de diretores",
        date=date(2026, 9, 3),
        start_time=time(9),
        end_time=time(10),
        building_id=building.id,
        role_type_id=role_type.id,
        participant_mode="LISTED",
    )
    db_session.add_all([role, meeting])
    await db_session.flush()
    db_session.add_all(
        [
            models.TeacherRoleSlot(
                organization_id=org.id,
                teacher_role_id=role.id,
                timeslot_id=timeslot.id,
                week=1,
            ),
            models.SchoolMeetingTeacher(
                organization_id=org.id, meeting_id=meeting.id, teacher_id=teacher.id
            ),
            models.SchoolMeetingTeacher(
                organization_id=org.id, meeting_id=meeting.id, teacher_id=other.id
            ),
        ]
    )
    class_id, course_id, role_id, meeting_id, org_id, other_id = (
        school_class.id,
        course.id,
        role.id,
        meeting.id,
        org.id,
        other.id,
    )
    await db_session.commit()

    await db_session.execute(delete(models.Teacher).where(models.Teacher.id == teacher.id))
    await db_session.commit()
    db_session.expire_all()

    preserved_class = await db_session.get(models.Class, class_id)
    preserved_course = await db_session.get(models.Course, course_id)
    preserved_meeting = await db_session.get(models.SchoolMeeting, meeting_id)
    assert preserved_class is not None and preserved_class.director_teacher_id is None
    assert preserved_class.organization_id == org_id
    assert preserved_course is not None and preserved_course.director_teacher_id is None
    assert preserved_course.organization_id == org_id
    assert preserved_meeting is not None and preserved_meeting.organization_id == org_id
    assert await db_session.get(models.TeacherRole, role_id) is None
    assert (
        await db_session.scalar(
            select(func.count())
            .select_from(models.TeacherRoleSlot)
            .where(models.TeacherRoleSlot.teacher_role_id == role_id)
        )
        == 0
    )
    attendees = (
        await db_session.scalars(
            select(models.SchoolMeetingTeacher.teacher_id).where(
                models.SchoolMeetingTeacher.meeting_id == meeting_id
            )
        )
    ).all()
    assert attendees == [other_id]


async def test_removing_class_course_and_building_keeps_referencing_rows_inside_the_school(
    clean_database, db_session
):
    org, teacher, _other, role_type, building = await _org_with_two_teachers(
        db_session, "set_null_refs"
    )
    course = models.Course(organization_id=org.id, name="Curso Null", abbreviation="CNUL")
    db_session.add(course)
    await db_session.flush()
    school_class = models.Class(
        organization_id=org.id,
        name="10NUL",
        size=20,
        start_year=2026,
        end_year=2029,
        grade_level=10,
        course_id=course.id,
        building_id=building.id,
    )
    db_session.add(school_class)
    await db_session.flush()
    role = models.TeacherRole(
        organization_id=org.id,
        teacher_id=teacher.id,
        role_type_id=role_type.id,
        annual_minutes=600,
        class_id=school_class.id,
        course_id=course.id,
    )
    meeting = models.SchoolMeeting(
        organization_id=org.id,
        title="Reunião no edifício",
        date=date(2026, 9, 4),
        start_time=time(9),
        end_time=time(10),
        building_id=building.id,
        role_type_id=role_type.id,
        participant_mode="ALL",
    )
    db_session.add_all([role, meeting])
    await db_session.flush()
    class_id, course_id, building_id, role_id, meeting_id, role_type_id, org_id = (
        school_class.id,
        course.id,
        building.id,
        role.id,
        meeting.id,
        role_type.id,
        org.id,
    )
    await db_session.commit()

    await db_session.execute(delete(models.Class).where(models.Class.id == class_id))
    await db_session.commit()
    db_session.expire_all()
    stored_role = await db_session.get(models.TeacherRole, role_id)
    assert stored_role is not None and stored_role.class_id is None
    assert stored_role.course_id == course_id and stored_role.organization_id == org_id

    await db_session.execute(delete(models.Course).where(models.Course.id == course_id))
    await db_session.commit()
    db_session.expire_all()
    stored_role = await db_session.get(models.TeacherRole, role_id)
    assert stored_role is not None and stored_role.course_id is None
    assert stored_role.organization_id == org_id

    await db_session.execute(
        delete(models.SchoolBuilding).where(models.SchoolBuilding.id == building_id)
    )
    await db_session.commit()
    db_session.expire_all()
    stored_meeting = await db_session.get(models.SchoolMeeting, meeting_id)
    assert stored_meeting is not None and stored_meeting.building_id is None
    assert stored_meeting.role_type_id == role_type_id
    assert stored_meeting.organization_id == org_id


# ============================================================
# W26 PRIVACY AND AUDITS
# ============================================================
def test_privacy_registry_covers_every_new_role_and_meeting_table():
    validate_privacy_table_registry()
    for table in ROLE_TABLES:
        assert PRIVACY_TABLES[table] == "delete"


async def test_roles_schema_passes_trigger_and_integrity_audits(clean_database, monkeypatch):
    monkeypatch.setattr(audit_triggers, "engine_async", test_engine)
    assert await audit_triggers._check_triggers() == []
    with sync_test_engine.connect() as connection:
        assert audit_database_integrity._audit_connection(connection) == []


# ============================================================
# W24 DSD IMPORT END TO END
# ============================================================
def _role_school_sheets(rows: list[dict[str, object]]) -> dict[str, list[list]]:
    sheets = school_plan_sheets(classes=2, teachers=3, subjects_per_class=1, modules_per_subject=1)
    columns = {"DT": 8, "DC": 11, "Outros": 13}
    for label, column in columns.items():
        sheets["DSD"][0][column] = label
    for row in sheets["DSD"][1:]:
        for column in columns.values():
            row[column] = ""
    for index, values in enumerate(rows, start=1):
        for label, value in values.items():
            sheets["DSD"][index][columns[label]] = value
    return sheets


def _body(sheets, **answers) -> dict:
    content = base64.b64encode(workbook_bytes(sheets)).decode("ascii")
    return {
        "file": {"filename": "plano-carregos.xlsx", "content_base64": content},
        "answers": {
            "class_sizes": answers.get("class_sizes", []),
            "joint_partners": answers.get("joint_partners", []),
        },
    }


def _sizes(sheets, size: int = 24) -> list[dict]:
    codes = dict.fromkeys(f"{row[1]}{row[2]}" for row in sheets["Matrizes"][1:])
    return [{"class_code": code, "size": size} for code in codes]


async def _seed_school_year(db_session, org_id: int) -> None:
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


async def _role_rows(db_session, org_id: int) -> set[tuple]:
    db_session.expire_all()
    rows = (
        await db_session.execute(
            select(
                models.Teacher.process_number,
                models.SchoolRoleType.code,
                models.TeacherRole.annual_minutes,
                models.TeacherRole.source,
                models.TeacherRole.protected,
                models.TeacherRole.class_id,
                models.TeacherRole.course_id,
            )
            .join(models.Teacher, models.Teacher.id == models.TeacherRole.teacher_id)
            .join(
                models.SchoolRoleType,
                models.SchoolRoleType.id == models.TeacherRole.role_type_id,
            )
            .where(models.TeacherRole.organization_id == org_id)
        )
    ).all()
    return {tuple(row) for row in rows}


async def test_dsd_import_replaces_imported_roles_and_preserves_manual_roles(
    clean_database, async_client: AsyncClient, db_session, clerk_admin_headers: dict
):
    org_id = await db_session.scalar(
        select(models.Organization.id).where(models.Organization.clerk_org_id == "org_test_001")
    )
    await _seed_school_year(db_session, org_id)
    first = _role_school_sheets(
        [
            {"DT": 80, "DC": 25, "Outros": 0},
            {"DT": "", "DC": 0, "Outros": 10.5},
            {"DT": 0, "DC": "", "Outros": ""},
        ]
    )
    response = await async_client.post(
        COMMIT,
        json=_body(first, class_sizes=_sizes(first)),
        headers=clerk_admin_headers,
    )
    assert response.status_code == 201, response.text
    assert await _role_rows(db_session, org_id) == {
        ("00001", "DT", 4800, "dsd_import", False, None, None),
        ("00001", "DC", 1500, "dsd_import", False, None, None),
        ("00002", "OUTROS", 630, "dsd_import", False, None, None),
    }

    teacher_id = await db_session.scalar(
        select(models.Teacher.id).where(
            models.Teacher.organization_id == org_id,
            models.Teacher.process_number == "00001",
        )
    )
    role_type_id = await db_session.scalar(
        select(models.SchoolRoleType.id).where(
            models.SchoolRoleType.organization_id == org_id,
            models.SchoolRoleType.code == "DT",
        )
    )
    db_session.add(
        models.TeacherRole(
            organization_id=org_id,
            teacher_id=teacher_id,
            role_type_id=role_type_id,
            annual_minutes=6000,
            protected=False,
            source="manual",
        )
    )
    await db_session.commit()

    second = _role_school_sheets(
        [
            {"DT": 100, "DC": "", "Outros": 0},
            {"DT": 0, "DC": "", "Outros": ""},
            {"DT": "", "DC": "", "Outros": ""},
        ]
    )
    response = await async_client.post(COMMIT, json=_body(second), headers=clerk_admin_headers)
    assert response.status_code == 201, response.text
    assert await _role_rows(db_session, org_id) == {
        ("00001", "DT", 6000, "dsd_import", False, None, None),
        ("00001", "DT", 6000, "manual", False, None, None),
    }
    assert (
        await db_session.scalar(
            select(func.count())
            .select_from(models.SchoolRoleType)
            .where(models.SchoolRoleType.organization_id == org_id)
        )
        == 4
    )


async def test_dsd_import_resolves_lowercase_and_alternate_role_codes(
    clean_database, async_client: AsyncClient, db_session, clerk_admin_headers: dict
):
    org_id = await db_session.scalar(
        select(models.Organization.id).where(models.Organization.clerk_org_id == "org_test_001")
    )
    await _seed_school_year(db_session, org_id)
    await foundation_service.ensure_default_role_types(db_session, org_id)
    dt = await db_session.scalar(
        select(models.SchoolRoleType).where(
            models.SchoolRoleType.organization_id == org_id,
            models.SchoolRoleType.code == "DT",
        )
    )
    dc = await db_session.scalar(
        select(models.SchoolRoleType).where(
            models.SchoolRoleType.organization_id == org_id,
            models.SchoolRoleType.code == "DC",
        )
    )
    dt.code = "direcao_turma"
    dc.code = "dc"
    await db_session.commit()

    sheets = _role_school_sheets(
        [
            {"DT": 80, "DC": 25, "Outros": 10},
            {"DT": 0, "DC": "", "Outros": ""},
            {"DT": "", "DC": "", "Outros": ""},
        ]
    )
    response = await async_client.post(
        COMMIT,
        json=_body(sheets, class_sizes=_sizes(sheets)),
        headers=clerk_admin_headers,
    )

    assert response.status_code == 201, response.text
    assert await _role_rows(db_session, org_id) == {
        ("00001", "direcao_turma", 4800, "dsd_import", False, None, None),
        ("00001", "dc", 1500, "dsd_import", False, None, None),
        ("00001", "OUTROS", 600, "dsd_import", False, None, None),
    }


async def test_dsd_import_rejects_an_archived_role_type_instead_of_dropping_hours(
    clean_database, async_client: AsyncClient, db_session, clerk_admin_headers: dict
):
    org_id = await db_session.scalar(
        select(models.Organization.id).where(models.Organization.clerk_org_id == "org_test_001")
    )
    await _seed_school_year(db_session, org_id)
    await foundation_service.ensure_default_role_types(db_session, org_id)
    dt = await db_session.scalar(
        select(models.SchoolRoleType).where(
            models.SchoolRoleType.organization_id == org_id,
            models.SchoolRoleType.code == "DT",
        )
    )
    dt.is_archived = True
    await db_session.commit()

    sheets = _role_school_sheets(
        [
            {"DT": 80, "DC": 0, "Outros": 0},
            {"DT": "", "DC": "", "Outros": ""},
            {"DT": "", "DC": "", "Outros": ""},
        ]
    )
    response = await async_client.post(
        COMMIT,
        json=_body(sheets, class_sizes=_sizes(sheets)),
        headers=clerk_admin_headers,
    )

    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "role_type_not_found"
    assert detail["context"]["resource"] == "role_type"
    assert "DT" in detail["context"]["codes"]
    assert await _role_rows(db_session, org_id) == set()
