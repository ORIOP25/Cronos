"""Hours given before Cronos: the pre-filled model, its validation and its atomic write (S20a).

Scenario IDs (F1-R28, R31, R40, R48, F1-I01, F1-I06) come from the phase 1 WBS. The
model is loaded through the generic import service, exactly as the import endpoints do.
"""

from __future__ import annotations

import base64
import csv
import io
from datetime import date

import pytest
from joint_lesson_support import seed_joint_pair
from sqlalchemy import func, select
from test_planned_credit import FIRST_DAY, NOW, _given, _lessons, _school, _settle

from app import models, schemas
from app.core.auth import Actor
from app.core.exceptions import AppError
from app.scheduler.domain.debt import DebtOrigin
from app.scheduler.infrastructure.models import (
    CurricularAssignment,
    CurricularExecution,
)
from app.scheduler.infrastructure.progress import (
    load_execution_entries,
    load_open_debt,
    record_debt,
)
from app.services import bulk_import_service, class_service
from app.services.bulk_import_policy import OpeningHoursImport
from app.services.opening_hours_service import (
    OpeningHoursWriteError,
    commit_opening_hours,
    lock_year,
)
from app.services.school_year_reset_service import SchoolYearResetService
from tests._support.db_fixtures import create_completed_organization, create_teacher_profile
from tests._support.scheduler_v1 import add_class_sharing_subject

pytestmark = pytest.mark.postgresql

HOURS_COLUMN = "Horas já dadas"


def _actor(seed) -> Actor:
    return Actor(
        account_id=seed.membership.account_id,
        clerk_user_id="opening_admin",
        organization_id=seed.organization.id,
        membership_id=seed.membership.id,
        can_admin=True,
        can_teach=False,
        teacher_id=None,
    )


def _rows(content: bytes) -> tuple[list[str], list[list[str]]]:
    reader = csv.reader(io.StringIO(content.decode("utf-8-sig")), delimiter=";")
    headers = next(reader)
    return headers, list(reader)


def _filled(content: bytes, values: dict[str, str]) -> bytes:
    """Write ``values`` (class name, or class name/module name) in the hours column."""
    headers, rows = _rows(content)
    output = io.StringIO(newline="")
    writer = csv.writer(output, delimiter=";", lineterminator="\r\n")
    writer.writerow(headers)
    column = headers.index(HOURS_COLUMN)
    for row in rows:
        for label, value in values.items():
            class_name, _, module_name = label.partition("/")
            if row[headers.index("Nome da turma")] == class_name and (
                not module_name or row[headers.index("Nome do módulo")] == module_name
            ):
                row[column] = value
        writer.writerow(row)
    return b"\xef\xbb\xbf" + output.getvalue().encode("utf-8")


def _request(content: bytes) -> schemas.BulkImportFilesRequest:
    return schemas.BulkImportFilesRequest(
        files=schemas.BulkImportFiles(
            opening_hours=schemas.BulkImportFilePayload(
                filename="Cronos_HorasJaDadas_Template.csv",
                content_base64=base64.b64encode(content).decode("ascii"),
            )
        )
    )


async def _template(db_session, seed) -> bytes:
    return await bulk_import_service.template_bytes(
        db_session, seed.organization.id, "opening_hours"
    )


async def _validate(db_session, seed, values: dict[str, str]):
    content = _filled(await _template(db_session, seed), values)
    return await bulk_import_service.validate(db_session, _request(content), seed.organization.id)


async def _load(db_session, seed, values: dict[str, str]):
    content = _filled(await _template(db_session, seed), values)
    response = await bulk_import_service.commit_import(
        db_session, _request(content), seed.organization.id, _actor(seed)
    )
    await db_session.commit()
    return response


async def _load_error(db_session, seed, values: dict[str, str]) -> AppError:
    content = _filled(await _template(db_session, seed), values)
    with pytest.raises(AppError) as raised:
        await bulk_import_service.commit_import(
            db_session, _request(content), seed.organization.id, _actor(seed)
        )
    return raised.value


def _errors(response) -> list[tuple[str, int | None]]:
    return [(item.code, item.line) for item in response.issues if item.severity == "error"]


async def _executions(db_session) -> int:
    return await db_session.scalar(select(func.count()).select_from(CurricularExecution))


async def _origin_entries(db_session, seed, assignment_id=None):
    entries = await load_execution_entries(
        db_session, seed.organization.id, assignment_id or seed.assignment.id
    )
    return [
        (entry.origin, entry.revision, sum(credit.minutes for credit in entry.credits))
        for entry in entries
        if entry.origin.startswith("opening:")
    ]


def _origin(seed, class_id=None, module_id=None) -> str:
    return f"opening:{seed.year.id}:{class_id or seed.class_.id}:{module_id or seed.module.id}"


async def test_the_model_is_prefilled_with_class_subject_module_and_module_hours(db_session):
    seed, _ = await _school(db_session, prefix="tpl")

    headers, rows = _rows(await _template(db_session, seed))

    assert headers == [
        "Sigla do curso",
        "Nome da turma",
        "Nome da disciplina",
        "Ordem do módulo",
        "Código do módulo",
        "Nome do módulo",
        "Nome do professor",
        "Horas do módulo",
        HOURS_COLUMN,
    ]
    assert rows == [["C", "A", "Subject", "1", "", "Module", "Prof. Teste", "25", ""]]
    assert (
        bulk_import_service.template_filename("opening_hours") == "Cronos_HorasJaDadas_Template.csv"
    )


async def test_loading_hours_credits_the_current_holder_with_the_opening_origin(db_session):
    seed, _ = await _school(db_session, prefix="load")

    response = await _load(db_session, seed, {"A": "10"})

    assert response.created_counts["opening_hours"] == 1
    assert await _given(db_session, seed) == 600
    assert await _origin_entries(db_session, seed) == [(_origin(seed), 1, 600)]
    open_debt, _ = await load_open_debt(db_session, seed.organization.id, [seed.assignment.id])
    assert sum(open_debt.values()) == 0


async def test_the_preview_counts_the_lines_and_the_changes_and_saves_nothing_i06(db_session):
    seed, _ = await _school(db_session, prefix="i06")
    before = await _executions(db_session)

    response = await _validate(db_session, seed, {"A": "10"})

    assert response.can_commit is True
    assert response.preview.counts["opening_hours"] == 1
    assert response.preview.counts["opening_hours_changed"] == 1
    (item,) = [row for row in response.preview.items if row["resource"] == "opening_hours"]
    assert (item["class_name"], item["module_name"], item["line"]) == ("A", "Module", 2)
    assert (item["minutes_before"], item["minutes_after"]) == (0, 600)
    assert await _executions(db_session) == before
    assert await _given(db_session, seed) == 0
    await db_session.refresh(seed.state)
    assert (seed.state.input_revision, seed.state.planning_revision) == (0, 0)


async def test_r28_a_file_with_only_some_classes_leaves_the_others_alone(db_session):
    seed, _ = await _school(db_session, prefix="r28")
    class_b, assignment_b, _ = await add_class_sharing_subject(
        db_session, seed, name="B", module_minutes=1500
    )
    await db_session.commit()
    await _load(db_session, seed, {"A": "10", "B": "6"})

    response = await _load(db_session, seed, {"A": "4"})

    assert response.created_counts["opening_hours"] == 1
    assert await _given(db_session, seed) == 240
    assert await _given(db_session, seed, assignment_b.id) == 360
    assert await _origin_entries(db_session, seed, assignment_b.id) == [
        (_origin(seed, class_b.id), 1, 360)
    ]


async def test_an_empty_cell_changes_nothing_and_zero_erases(db_session):
    seed, _ = await _school(db_session, prefix="empty")
    await _load(db_session, seed, {"A": "10"})
    executions = await _executions(db_session)

    await _load(db_session, seed, {})
    assert await _given(db_session, seed) == 600
    assert await _executions(db_session) == executions

    await _load(db_session, seed, {"A": "0"})
    assert await _given(db_session, seed) == 0


async def test_a_correction_annuls_the_net_value_and_writes_the_new_one(db_session):
    seed, _ = await _school(db_session, prefix="fix")
    await _load(db_session, seed, {"A": "10"})
    await _load(db_session, seed, {"A": "8"})
    assert await _given(db_session, seed) == 480

    await _load(db_session, seed, {"A": "0"})

    assert await _given(db_session, seed) == 0
    assert await _origin_entries(db_session, seed) == [
        (_origin(seed), 1, 600),
        (_origin(seed), 2, -600),
        (_origin(seed), 3, 480),
        (_origin(seed), 4, -480),
    ]


async def test_the_same_value_writes_no_record_and_a_load_bumps_the_revisions_once(db_session):
    seed, _ = await _school(db_session, prefix="same")
    await _load(db_session, seed, {"A": "10"})
    await db_session.refresh(seed.state)
    assert (seed.state.input_revision, seed.state.planning_revision) == (1, 1)
    executions = await _executions(db_session)

    response = await _load(db_session, seed, {"A": "10"})

    assert response.created_counts["opening_hours"] == 0
    assert await _executions(db_session) == executions
    await db_session.refresh(seed.state)
    assert (seed.state.input_revision, seed.state.planning_revision) == (1, 1)

    await _load(db_session, seed, {"A": "7"})
    await db_session.refresh(seed.state)
    assert (seed.state.input_revision, seed.state.planning_revision) == (2, 2)


async def test_template_round_trip_changes_nothing(db_session):
    seed, _ = await _school(db_session, prefix="trip")
    await _load(db_session, seed, {"A": "10,5"})
    template = await _template(db_session, seed)
    assert _rows(template)[1][0][-1] == "10,5"
    executions = await _executions(db_session)

    response = await bulk_import_service.commit_import(
        db_session, _request(template), seed.organization.id, _actor(seed)
    )
    await db_session.commit()

    assert response.created_counts["opening_hours"] == 0
    assert await _executions(db_session) == executions
    assert await _given(db_session, seed) == 630


async def test_r31_opening_hours_and_counted_lessons_add_up_and_a_second_load_changes_nothing(
    db_session,
):
    seed, version = await _school(db_session, prefix="r31")
    await _load(db_session, seed, {"A": "10"})
    await _lessons(db_session, seed, version, 3)
    await _settle(db_session, seed)
    assert await _given(db_session, seed) == 780
    template = await _template(db_session, seed)
    assert _rows(template)[1][0][-1] == "10"

    response = await bulk_import_service.commit_import(
        db_session, _request(template), seed.organization.id, _actor(seed)
    )
    await db_session.commit()

    assert response.created_counts["opening_hours"] == 0
    assert await _given(db_session, seed) == 780


async def test_i01_the_opening_value_plus_the_counted_hours_cannot_pass_the_module(db_session):
    seed, version = await _school(db_session, prefix="i01")
    await _lessons(db_session, seed, version, 3)
    await _settle(db_session, seed)

    response = await _validate(db_session, seed, {"A": "23"})

    assert _errors(response) == [("hours_above_counted", 2)]
    message = next(item.message for item in response.issues if item.severity == "error")
    assert "23" in message and "3" in message and "25" in message
    assert (await _validate(db_session, seed, {"A": "22"})).can_commit is True
    error = await _load_error(db_session, seed, {"A": "23"})
    assert error.code == "bulk_import_validation_failed"
    assert await _given(db_session, seed) == 180


async def test_r48_more_hours_than_the_module_has_in_that_class_is_a_line_error(db_session):
    seed, _ = await _school(db_session, prefix="r48", module_minutes=1500)

    response = await _validate(db_session, seed, {"A": "30"})

    assert response.can_commit is False
    assert _errors(response) == [("hours_above_module", 2)]
    (issue,) = response.issues
    assert issue.field == "hours_given"
    assert "30" in issue.message and "25" in issue.message
    error = await _load_error(db_session, seed, {"A": "30"})
    assert error.code == "bulk_import_validation_failed"
    assert await _executions(db_session) == 0


async def test_module_hours_come_from_the_class_values_not_the_catalogue(db_session):
    seed, _ = await _school(db_session, prefix="own", module_minutes=1500)
    link_id = await db_session.scalar(
        select(models.ClassSubjectLink.id).where(models.ClassSubjectLink.class_id == seed.class_.id)
    )
    await db_session.execute(
        models.class_subject_module.update()
        .where(models.class_subject_module.c.class_subject_link_id == link_id)
        .values(required_minutes=600)
    )
    await db_session.commit()

    assert _rows(await _template(db_session, seed))[1][0][-2] == "10"
    assert _errors(await _validate(db_session, seed, {"A": "11"})) == [("hours_above_module", 2)]
    assert (await _validate(db_session, seed, {"A": "10"})).can_commit is True


@pytest.mark.parametrize(
    ("value", "code"),
    [("abc", "hours_invalid"), ("-1", "hours_negative"), ("0,001", "hours_invalid")],
)
async def test_a_bad_number_is_a_line_error(db_session, value, code):
    seed, _ = await _school(db_session, prefix=f"num{abs(hash(value)) % 999}")

    assert _errors(await _validate(db_session, seed, {"A": value})) == [(code, 2)]


async def test_unknown_class_subject_and_module_and_repeated_line_are_line_errors(db_session):
    seed, _ = await _school(db_session, prefix="ref")
    headers, rows = _rows(await _template(db_session, seed))
    base = rows[0]

    def with_change(index: int, value: str) -> list[str]:
        row = list(base)
        row[index] = value
        return row

    cases = [
        (with_change(1, "Z"), "class_reference_missing"),
        (with_change(2, "Outra"), "subject_reference_missing"),
        (with_change(3, "9"), "module_reference_missing"),
        (with_change(5, "Outro nome"), "module_reference_missing"),
    ]
    for row, code in cases:
        row[-1] = "1"
        response = await bulk_import_service.validate(
            db_session, _request(_csv(headers, [row])), seed.organization.id
        )
        assert _errors(response) == [(code, 2)]
    repeated = list(base)
    repeated[-1] = "1"
    response = await bulk_import_service.validate(
        db_session, _request(_csv(headers, [repeated, repeated])), seed.organization.id
    )
    assert _errors(response) == [("duplicate_in_batch", 3)]


def _csv(headers: list[str], rows: list[list[str]]) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.writer(output, delimiter=";", lineterminator="\r\n")
    writer.writerow(headers)
    writer.writerows(rows)
    return b"\xef\xbb\xbf" + output.getvalue().encode("utf-8")


async def test_a_wrong_header_is_refused(db_session):
    seed, _ = await _school(db_session, prefix="head")

    response = await bulk_import_service.validate(
        db_session,
        _request(b"Nome da sala;Tipo de sala;Capacidade\r\nS;Normal;20\r\n"),
        seed.organization.id,
    )

    assert response.can_commit is False
    assert response.issues[0].line == 1


async def test_w03_a_module_without_any_teacher_refuses_hours_with_that_cause(db_session):
    seed, _ = await _school(db_session, prefix="w03")
    await db_session.execute(models.ClassSubjectLink.__table__.update().values(teacher_id=None))
    await db_session.commit()

    response = await _validate(db_session, seed, {"A": "5"})

    assert _errors(response) == [("module_without_teacher", 2)]
    assert (await _validate(db_session, seed, {"A": "0"})).can_commit is True


async def test_w15_without_a_school_year_the_model_says_what_is_missing(db_session):
    organization, _user = await create_completed_organization(
        db_session, clerk_user_id="w15_admin", clerk_org_id="w15_org"
    )
    content = (
        "Sigla do curso;Nome da turma;Nome da disciplina;Ordem do módulo;Código do módulo;"
        "Nome do módulo;Nome do professor;Horas do módulo;Horas já dadas\r\n"
        "C;A;S;1;;M;P;25;5\r\n"
    ).encode()

    response = await bulk_import_service.validate(db_session, _request(content), organization.id)
    with pytest.raises(AppError) as raised:
        await _template_for(db_session, organization.id)

    assert [(item.code, item.line) for item in response.issues] == [("school_year_missing", None)]
    assert "ano letivo" in response.issues[0].message
    assert raised.value.public_context == {"reason": "no_school_year"}


async def _template_for(db_session, organization_id: int) -> bytes:
    return await bulk_import_service.template_bytes(db_session, organization_id, "opening_hours")


async def test_hours_before_cronos_never_settle_absence_debt(db_session):
    seed, _ = await _school(db_session, prefix="debt")
    await record_debt(
        db_session,
        seed.organization.id,
        seed.year.id,
        seed.assignment.id,
        DebtOrigin(
            "occurrence:1",
            1,
            date(2026, 9, 22),
            120,
            seed.membership.id,
            "Falta",
            recorded_at=NOW,
        ),
    )
    await db_session.commit()

    await _load(db_session, seed, {"A": "5"})

    open_debt, _ = await load_open_debt(db_session, seed.organization.id, [seed.assignment.id])
    assert sum(open_debt.values()) == 120
    assert await _given(db_session, seed) == 300


async def test_a_value_the_open_debt_does_not_leave_room_for_is_a_line_error(db_session):
    seed, _ = await _school(db_session, prefix="room", module_minutes=1500)
    await record_debt(
        db_session,
        seed.organization.id,
        seed.year.id,
        seed.assignment.id,
        DebtOrigin(
            "occurrence:2",
            1,
            date(2026, 9, 22),
            600,
            seed.membership.id,
            "Falta",
            recorded_at=NOW,
        ),
    )
    await db_session.commit()

    assert _errors(await _validate(db_session, seed, {"A": "16"})) == [("hours_above_open_debt", 2)]
    assert (await _validate(db_session, seed, {"A": "15"})).can_commit is True


async def test_a_ledger_refusal_at_the_write_is_a_line_error_and_nothing_is_kept(db_session):
    seed, _ = await _school(db_session, prefix="ledger", module_minutes=1500)
    await record_debt(
        db_session,
        seed.organization.id,
        seed.year.id,
        seed.assignment.id,
        DebtOrigin(
            "occurrence:3",
            1,
            date(2026, 9, 22),
            600,
            seed.membership.id,
            "Falta",
            recorded_at=NOW,
        ),
    )
    await db_session.commit()
    year, state = await lock_year(db_session, seed.organization.id)
    item = OpeningHoursImport(seed.class_.id, seed.subject.id, seed.module.id, 1500, 0, 7)

    with pytest.raises(OpeningHoursWriteError) as raised:
        await commit_opening_hours(
            db_session,
            seed.organization.id,
            year,
            state,
            (item,),
            membership_id=seed.membership.id,
            now_utc=NOW,
        )
    await db_session.rollback()

    assert (raised.value.issue.code, raised.value.issue.line) == ("hours_above_open_debt", 7)
    assert await _executions(db_session) == 0


async def test_r40_resetting_the_year_annuls_the_hours_and_loading_again_works(db_session):
    seed, version = await _school(db_session, prefix="r40")
    await _load(db_session, seed, {"A": "10"})
    await _lessons(db_session, seed, version, 5)
    await _settle(db_session, seed)
    assert await _given(db_session, seed) == 900

    await SchoolYearResetService(db_session).reset_year(
        seed.organization.id, reset_by_membership_id=seed.membership.id
    )
    await db_session.commit()

    assert await _given(db_session, seed) == 0
    assert _rows(await _template(db_session, seed))[1][0][-1] == ""
    await _load(db_session, seed, {"A": "12"})
    assert await _given(db_session, seed) == 720
    revisions = [revision for _, revision, _ in await _origin_entries(db_session, seed)]
    assert revisions == sorted(set(revisions)) and revisions[-1] == len(revisions)


async def test_a_module_that_changed_teacher_has_its_hours_moved_to_the_new_holder(db_session):
    seed, _ = await _school(db_session, prefix="move", module_minutes=600)
    second = models.Module(
        organization_id=seed.organization.id,
        subject_id=seed.subject.id,
        name="Segundo",
        required_minutes=900,
        order=1,
    )
    db_session.add(second)
    await db_session.flush()
    link_id = await db_session.scalar(
        select(models.ClassSubjectLink.id).where(models.ClassSubjectLink.class_id == seed.class_.id)
    )
    teacher_two = await create_teacher_profile(db_session, organization_id=seed.organization.id)
    teacher_three = await create_teacher_profile(db_session, organization_id=seed.organization.id)
    selection = models.class_subject_module
    await db_session.execute(
        selection.insert().values(
            organization_id=seed.organization.id,
            class_subject_link_id=link_id,
            module_id=second.id,
            teacher_id=teacher_two.id,
        )
    )
    await db_session.commit()
    await _load(db_session, seed, {"A/Segundo": "5"})
    old = await db_session.scalar(
        select(CurricularAssignment.id).where(
            CurricularAssignment.class_id == seed.class_.id,
            CurricularAssignment.teacher_id == teacher_two.id,
        )
    )
    assert await _given(db_session, seed, old) == 300

    await db_session.execute(
        selection.update()
        .where(selection.c.class_subject_link_id == link_id, selection.c.module_id == second.id)
        .values(teacher_id=teacher_three.id)
    )
    await db_session.commit()
    response = await _load(db_session, seed, {"A/Segundo": "4"})

    assert response.created_counts["opening_hours"] == 1
    new = await db_session.scalar(
        select(CurricularAssignment.id).where(
            CurricularAssignment.class_id == seed.class_.id,
            CurricularAssignment.teacher_id == teacher_three.id,
        )
    )
    assert await _given(db_session, seed, old) == 0
    assert await _given(db_session, seed, new) == 240
    origin = _origin(seed, module_id=second.id)
    assert await _origin_entries(db_session, seed, old) == [(origin, 1, 300), (origin, 2, -300)]
    assert await _origin_entries(db_session, seed, new) == [(origin, 3, 240)]


async def test_two_schools_never_see_each_other_s_hours(db_session):
    first, _ = await _school(db_session, prefix="iso1")
    second, _ = await _school(db_session, prefix="iso2")

    await _load(db_session, first, {"A": "10"})

    assert await _given(db_session, first) == 600
    assert await _given(db_session, second) == 0
    assert _rows(await _template(db_session, second))[1][0][-1] == ""
    assert (
        await db_session.scalar(
            select(func.count())
            .select_from(CurricularExecution)
            .where(CurricularExecution.organization_id == second.organization.id)
        )
        == 0
    )


async def test_w12_a_joint_module_with_different_hours_between_classes_is_a_warning(db_session):
    seed, class_b, assignment_b, _group = await seed_joint_pair(
        db_session, clerk_user_id="w12_admin", clerk_org_id="w12_org", module_minutes=1500
    )
    await db_session.commit()

    response = await _validate(db_session, seed, {"A": "10", "B": "8"})

    assert response.can_commit is True
    warnings = [item for item in response.issues if item.severity == "warning"]
    assert [(item.code, item.line) for item in warnings] == [
        ("joint_hours_differ", 2),
        ("joint_hours_differ", 3),
    ]
    assert "10" in warnings[0].message and "8" in warnings[0].message
    equal = await _validate(db_session, seed, {"A": "8", "B": "8"})
    assert [item for item in equal.issues if item.severity == "warning"] == []
    commit = await _load(db_session, seed, {"A": "10", "B": "8"})
    assert [item.code for item in commit.warnings] == ["joint_hours_differ"] * 2
    assert await _given(db_session, seed, assignment_b.id) == 480


async def test_the_class_page_shows_the_hours_before_cronos_and_the_date_they_end(db_session):
    seed, version = await _school(db_session, prefix="page")
    page = await class_service.get_class_full_details(
        db_session, seed.class_.id, seed.organization.id
    )
    assert page["before_cronos_until"] is None
    await _load(db_session, seed, {"A": "10"})
    await _lessons(db_session, seed, version, 2)
    await _settle(db_session, seed)

    page = await class_service.get_class_full_details(
        db_session, seed.class_.id, seed.organization.id
    )

    (subject,) = page["subjects"]
    (module,) = subject["modules"]
    assert module["hours_before_cronos"] == 10.0
    assert module["hours_completed"] == 12.0
    assert page["before_cronos_until"] == date(2026, 9, 21)
    assert schemas.ModuleProgressRead.model_validate(module).hours_before_cronos == 10.0
    assert FIRST_DAY.date() == date(2026, 9, 22)
