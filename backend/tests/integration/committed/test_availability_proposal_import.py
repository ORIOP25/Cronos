"""Import the school's availability proposals workbook (Phase 3 S18)."""

from __future__ import annotations

import base64
import json
from datetime import date, time

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import models, schemas
from app.config import settings
from app.scheduler.domain.availability_marks import (
    ADDITIONAL_SCORE,
    LESSONS_SCORE,
    ROLES_SCORE,
)
from app.services import grid_version_service, settings_service
from tests._support.db_fixtures import create_org_and_user, create_teacher_profile
from tests._support.school_workbooks import workbook_bytes

pytestmark = pytest.mark.postgresql

API = settings.API_V1_STR
VALIDATE = f"{API}/imports/availability-proposals/validate"
COMMIT = f"{API}/imports/availability-proposals/commit"
WORKBOOK_VALIDATE = f"{API}/imports/workbook/validate"
AT = "2026-09-01T10:00:00+01:00"


async def _org_id(db_session: AsyncSession, clerk_org_id: str = "org_test_001") -> int:
    return await db_session.scalar(
        select(models.Organization.id).where(models.Organization.clerk_org_id == clerk_org_id)
    )


def _bulk(**changes) -> schemas.TimeslotBulkCreate:
    payload = {
        "start_time": "08:00",
        "end_time": "10:00",
        "slot_duration_minutes": 50,
        "break_duration_minutes": 10,
        "break_overrides": [],
        "days_of_week": [0],
    }
    payload.update(changes)
    return schemas.TimeslotBulkCreate(**payload)


def _command(timeslots: schemas.TimeslotBulkCreate) -> schemas.GridConfigurationCommand:
    return schemas.GridConfigurationCommand(
        grid_settings=schemas.OrganizationGridSettingsUpsert(),
        timeslots=timeslots,
    )


async def _seed_year_and_settings(
    db_session: AsyncSession, organization_id: int
) -> models.SchedulerSchoolYear:
    year = models.SchedulerSchoolYear(
        organization_id=organization_id,
        label="2026/2027",
        start_date=date(2026, 9, 1),
        hard_end_date=date(2027, 7, 15),
        timezone="Europe/Lisbon",
    )
    db_session.add(year)
    await db_session.flush()
    db_session.add(
        models.SchedulerSchoolYearState(organization_id=organization_id, school_year_id=year.id)
    )
    await settings_service.upsert_settings(
        db_session,
        organization_id,
        schemas.OrganizationSettingsUpsert(
            school_start_date=date(2026, 9, 1),
            school_hard_end_date=date(2027, 7, 31),
            preferred_end_date=date(2027, 6, 30),
            repair_stability_window_days=0,
        ),
    )
    return year


async def _setup_school(db_session: AsyncSession, organization_id: int) -> dict:
    """Active year, settings, and two grid buildings (8 and 7 blocks) plus a no-grid venue."""
    year = await _seed_year_and_settings(db_session, organization_id)
    await settings_service.save_and_regenerate_grid(
        db_session,
        organization_id,
        _command(_bulk(days_of_week=[0, 1, 2, 3])),
    )
    sede = await grid_version_service.read_building(db_session, organization_id, None)
    polo = models.SchoolBuilding(
        organization_id=organization_id,
        name="Polo",
        code="P-2",
        has_own_grid=True,
        sort_order=1,
    )
    db_session.add(polo)
    await db_session.flush()
    await settings_service.save_and_regenerate_grid(
        db_session,
        organization_id,
        _command(
            _bulk(
                days_of_week=list(range(7)),
                start_time="14:00",
                end_time="14:50",
                break_duration_minutes=0,
            )
        ),
        building_id=polo.id,
    )
    external = models.SchoolBuilding(
        organization_id=organization_id,
        name="Externo",
        code="EXT",
        has_own_grid=False,
        sort_order=2,
    )
    db_session.add(external)
    await db_session.commit()
    return {"year": year, "sede": sede, "polo": polo, "external": external}


async def _teacher(
    db_session: AsyncSession, organization_id: int, process_number: str, name: str
) -> models.Teacher:
    teacher = await create_teacher_profile(db_session, organization_id=organization_id, name=name)
    teacher.process_number = process_number
    await db_session.commit()
    return teacher


async def _blocks_by_building(
    db_session: AsyncSession, organization_id: int
) -> dict[str, list[tuple[int, int]]]:
    """Timeslot ids and weekdays per building code in grid position order."""
    buildings = (
        await db_session.scalars(
            select(models.SchoolBuilding)
            .where(models.SchoolBuilding.organization_id == organization_id)
            .order_by(models.SchoolBuilding.sort_order, models.SchoolBuilding.id)
        )
    ).all()
    today = await grid_version_service.school_today(db_session, organization_id)
    result: dict[str, list[tuple[int, int]]] = {}
    for building in buildings:
        if building.has_own_grid:
            resolved = await grid_version_service.resolve_grid(
                db_session, organization_id, today, building_id=building.id
            )
        else:
            resolved = await grid_version_service.resolve_grid(db_session, organization_id, today)
        result[building.code] = [(block.id, block.day_of_week) for block in resolved.blocks]
    return result


def _cell(day: int, slot: str, kind: str, week: int = 0) -> dict:
    return {"day": day, "slot": slot, "kind": kind, "week": week}


def _full(day: int, week: int = 0, site: str | None = None) -> dict:
    value = {"day": day, "week": week}
    if site is not None:
        value["site"] = site
    return value


def _lunch(day: int, site: str, start: int, week: int = 0) -> dict:
    return {"day": day, "site": site, "start": start, "week": week}


def _proposal(
    teacher: str,
    proposal_id: str,
    *,
    at: str = AT,
    status: str = "submitted",
    met: bool = True,
    mode: str = "weekly",
    cells: tuple = (),
    full_days: tuple = (),
    lunches: tuple = (),
    notes: str | None = None,
) -> dict:
    payload: dict = {
        "mode": mode,
        "cells": list(cells),
        "fullDays": list(full_days),
        "lunches": list(lunches),
    }
    if notes is not None:
        payload["notes"] = notes
    return {
        "key": proposal_id,
        "id": proposal_id,
        "teacherId": teacher,
        "at": at,
        "status": status,
        "counts": {"met": met},
        "payload": payload,
    }


def _body(proposals: list[dict], answers: list[dict] | None = None) -> dict:
    rows = [["key", "json"], *[[item["key"], json.dumps(item)] for item in proposals]]
    content = base64.b64encode(workbook_bytes({"PROPOSTAS": rows})).decode("ascii")
    return {
        "file": {"filename": "propostas.xlsx", "content_base64": content},
        "answers": answers or [],
    }


async def _count(db_session: AsyncSession, table) -> int:
    return await db_session.scalar(select(func.count()).select_from(table))


async def _availability(db_session: AsyncSession, organization_id: int):
    rows = (
        await db_session.execute(
            select(
                models.Availability.teacher_id,
                models.Availability.timeslot_id,
                models.Availability.week,
                models.Availability.score,
            )
            .where(models.Availability.organization_id == organization_id)
            .order_by(
                models.Availability.teacher_id,
                models.Availability.week,
                models.Availability.timeslot_id,
            )
        )
    ).all()
    return [tuple(row) for row in rows]


async def _lunches(db_session: AsyncSession, organization_id: int):
    rows = (
        await db_session.execute(
            select(
                models.TeacherLunchPreference.teacher_id,
                models.TeacherLunchPreference.weekday,
                models.TeacherLunchPreference.week,
                models.TeacherLunchPreference.start_time,
            )
            .where(models.TeacherLunchPreference.organization_id == organization_id)
            .order_by(
                models.TeacherLunchPreference.teacher_id,
                models.TeacherLunchPreference.week,
                models.TeacherLunchPreference.weekday,
            )
        )
    ).all()
    return [tuple(row) for row in rows]


async def _teacher_flags(
    db_session: AsyncSession, teacher_ids: list[int]
) -> list[tuple[bool, date | None]]:
    rows = (
        await db_session.execute(
            select(
                models.Teacher.id,
                models.Teacher.availability_submitted,
                models.Teacher.availability_alternation_start,
            )
            .where(models.Teacher.id.in_(teacher_ids))
            .order_by(models.Teacher.id)
        )
    ).all()
    return [(row[1], row[2]) for row in rows]


async def _scheduler_version(db_session: AsyncSession, organization_id: int) -> int | None:
    return await db_session.scalar(
        select(models.SchedulerSchoolYearState.scheduler_state_version)
        .join(
            models.SchedulerSchoolYear,
            (
                models.SchedulerSchoolYear.organization_id
                == models.SchedulerSchoolYearState.organization_id
            )
            & (models.SchedulerSchoolYear.id == models.SchedulerSchoolYearState.school_year_id),
        )
        .where(
            models.SchedulerSchoolYearState.organization_id == organization_id,
            models.SchedulerSchoolYear.is_active.is_(True),
        )
    )


async def _events(db_session: AsyncSession, organization_id: int) -> int:
    return await db_session.scalar(
        select(func.count())
        .select_from(models.SchedulerStateVersionEvent)
        .where(models.SchedulerStateVersionEvent.organization_id == organization_id)
    )


async def _imports(db_session: AsyncSession, organization_id: int) -> int:
    return await db_session.scalar(
        select(func.count())
        .select_from(models.SchoolImport)
        .where(models.SchoolImport.organization_id == organization_id)
    )


async def _snapshot(db_session: AsyncSession, organization_id: int, teacher_ids: list[int]):
    return {
        "availability": await _availability(db_session, organization_id),
        "lunch": await _lunches(db_session, organization_id),
        "flags": await _teacher_flags(db_session, teacher_ids),
        "events": await _events(db_session, organization_id),
        "version": await _scheduler_version(db_session, organization_id),
        "imports": await _imports(db_session, organization_id),
    }


def _marks_as_positions(
    rows: list[tuple], blocks: dict[str, list[tuple[int, int]]], teacher_id: int
) -> dict[tuple[str, int], int]:
    position = {
        timeslot_id: (code, index)
        for code in ("E1", "P-2")
        for index, (timeslot_id, _day) in enumerate(blocks[code])
    }
    return {
        position[timeslot_id]: score
        for row_teacher, timeslot_id, week, score in rows
        if row_teacher == teacher_id and week == 1
    }


async def test_without_an_active_school_year_validate_and_commit_return_the_same_issue(
    async_client: AsyncClient,
    db_session: AsyncSession,
    clerk_admin_headers: dict,
):
    org_id = await _org_id(db_session)
    teacher = await _teacher(db_session, org_id, "P001", "Ana Exemplo")
    proposal = _proposal("P001", "A", mode="total")
    expected_message = "Configure o ano letivo em /config antes de importar as propostas."

    validated = await async_client.post(
        VALIDATE, json=_body([proposal]), headers=clerk_admin_headers
    )

    assert validated.status_code == 200
    preview = validated.json()
    assert preview["can_commit"] is False
    year_issues = [issue for issue in preview["issues"] if issue["code"] == "school_year_required"]
    assert len(year_issues) == 1
    assert year_issues[0]["severity"] == "error"
    assert year_issues[0]["message"] == expected_message

    refused = await async_client.post(COMMIT, json=_body([proposal]), headers=clerk_admin_headers)

    assert refused.status_code == 422
    detail = refused.json()["detail"]
    assert detail["code"] == "bulk_import_validation_failed"
    context = detail["context"]
    assert context["can_commit"] is False
    assert [issue for issue in context["issues"] if issue["code"] == "school_year_required"] == [
        {
            "code": "school_year_required",
            "severity": "error",
            "resource": "Ano letivo",
            "line": None,
            "field": None,
            "message": expected_message,
        }
    ]
    assert await _availability(db_session, org_id) == []
    assert await _teacher_flags(db_session, [teacher.id]) == [(False, None)]
    assert await _imports(db_session, org_id) == 0
    assert await _events(db_session, org_id) == 0


async def test_workbook_validate_recognises_propostas_and_only_admin_imports(
    async_client: AsyncClient,
    db_session: AsyncSession,
    clerk_admin_headers: dict,
    clerk_teacher_headers: dict,
):
    body = _body([_proposal("P001", "A")])
    workbook_body = {**body, "answers": {}}

    response = await async_client.post(
        WORKBOOK_VALIDATE, json=workbook_body, headers=clerk_admin_headers
    )
    assert response.status_code == 200
    preview = response.json()
    assert preview["kind"] == "availability_proposals"
    assert preview["can_commit"] is False
    assert preview["issues"] == []

    assert (
        await async_client.post(VALIDATE, json=body, headers=clerk_teacher_headers)
    ).status_code == 403
    assert (
        await async_client.post(COMMIT, json=body, headers=clerk_teacher_headers)
    ).status_code == 403


async def test_tie_question_blocks_commit_without_answer_and_writes_the_chosen_one(
    async_client: AsyncClient,
    db_session: AsyncSession,
    clerk_admin_headers: dict,
):
    org_id = await _org_id(db_session)
    await _setup_school(db_session, org_id)
    blocks = await _blocks_by_building(db_session, org_id)
    first_timeslot = blocks["E1"][0][0]
    teacher = await _teacher(db_session, org_id, "P001", "Ana Exemplo")
    first = _proposal("P001", "A", cells=(_cell(0, "E1-0", "main"),))
    second = _proposal(
        "P001",
        "B",
        cells=(_cell(0, "E1-0", "extra"),),
        lunches=(_lunch(0, "E1", 12 * 60 + 30),),
    )

    validated = await async_client.post(
        VALIDATE, json=_body([first, second]), headers=clerk_admin_headers
    )
    assert validated.status_code == 200
    preview = validated.json()
    assert preview["can_commit"] is False
    [question] = preview["questions"]
    assert question["teacher_id"] == "P001"
    assert [option["proposal_id"] for option in question["options"]] == ["A", "B"]
    assert [option["lessons"] for option in question["options"]] == [1, 0]
    assert [option["extras"] for option in question["options"]] == [0, 1]
    assert preview["counts"]["proposals"] == 2
    assert preview["counts"]["teachers"] == 1

    before = await _snapshot(db_session, org_id, [teacher.id])
    refused = await async_client.post(
        COMMIT, json=_body([first, second]), headers=clerk_admin_headers
    )
    assert refused.status_code == 422
    detail = refused.json()["detail"]
    assert detail["code"] == "bulk_import_validation_failed"
    assert detail["context"]["can_commit"] is False
    assert detail["context"]["questions"][0]["teacher_id"] == "P001"
    assert await _snapshot(db_session, org_id, [teacher.id]) == before

    committed = await async_client.post(
        COMMIT,
        json=_body([first, second], answers=[{"teacher_id": "P001", "proposal_id": "B"}]),
        headers=clerk_admin_headers,
    )
    assert committed.status_code == 201, committed.text
    data = committed.json()
    assert data["changed_teachers"] == 1
    assert data["import_id"] > 0
    assert await _availability(db_session, org_id) == [
        (teacher.id, first_timeslot, 1, ADDITIONAL_SCORE)
    ]
    assert await _lunches(db_session, org_id) == [(teacher.id, 0, 1, time(12, 30))]
    assert await _teacher_flags(db_session, [teacher.id]) == [(True, None)]
    assert await _imports(db_session, org_id) == 1
    record = await db_session.scalar(select(models.SchoolImport))
    assert record.kind == "availability_proposals"
    assert await _events(db_session, org_id) == before["events"] + 1
    assert await _scheduler_version(db_session, org_id) == before["version"] + 1
    newest = await db_session.scalar(
        select(models.SchedulerStateVersionEvent)
        .where(models.SchedulerStateVersionEvent.organization_id == org_id)
        .order_by(models.SchedulerStateVersionEvent.id.desc())
        .limit(1)
    )
    assert newest.after_metadata_json == {"changed_teachers": 1}
    assert newest.metadata_json == {"changed_teachers": 1}


async def test_same_instant_in_two_offsets_ties_and_a_later_instant_wins_without_question(
    async_client: AsyncClient,
    db_session: AsyncSession,
    clerk_admin_headers: dict,
):
    org_id = await _org_id(db_session)
    await _setup_school(db_session, org_id)
    blocks = await _blocks_by_building(db_session, org_id)
    sede = blocks["E1"]
    first_teacher = await _teacher(db_session, org_id, "P001", "Ana Exemplo")
    second_teacher = await _teacher(db_session, org_id, "P002", "Bruno Exemplo")
    tied_first = _proposal(
        "P001",
        "A",
        at="2026-09-01T10:00:00+01:00",
        cells=(_cell(0, "E1-0", "main"),),
    )
    tied_second = _proposal(
        "P001",
        "B",
        at="2026-09-01T09:00:00+00:00",
        cells=(_cell(0, "E1-0", "roles"),),
    )
    text_earlier = _proposal(
        "P002",
        "C",
        at="2026-09-01T10:00:00+01:00",
        cells=(_cell(0, "E1-0", "main"),),
    )
    later_instant = _proposal(
        "P002",
        "D",
        at="2026-09-01T09:30:00+00:00",
        cells=(_cell(0, "E1-1", "roles"),),
    )
    proposals = [tied_first, tied_second, text_earlier, later_instant]

    validated = await async_client.post(
        VALIDATE, json=_body(proposals), headers=clerk_admin_headers
    )
    preview = validated.json()
    assert preview["can_commit"] is False
    assert [question["teacher_id"] for question in preview["questions"]] == ["P001"]
    assert [option["proposal_id"] for option in preview["questions"][0]["options"]] == [
        "A",
        "B",
    ]

    committed = await async_client.post(
        COMMIT,
        json=_body(proposals, answers=[{"teacher_id": "P001", "proposal_id": "B"}]),
        headers=clerk_admin_headers,
    )
    assert committed.status_code == 201, committed.text
    assert committed.json()["changed_teachers"] == 2
    rows = await _availability(db_session, org_id)
    assert rows == sorted(
        [
            (first_teacher.id, sede[0][0], 1, ROLES_SCORE),
            (second_teacher.id, sede[1][0], 1, ROLES_SCORE),
        ]
    )


async def test_full_day_targets_site_cell_building_or_every_grid_building(
    async_client: AsyncClient,
    db_session: AsyncSession,
    clerk_admin_headers: dict,
):
    org_id = await _org_id(db_session)
    await _setup_school(db_session, org_id)
    blocks = await _blocks_by_building(db_session, org_id)
    teachers = {
        process: await _teacher(db_session, org_id, process, f"Professor {process}")
        for process in ("P001", "P002", "P003", "P004", "P005")
    }
    proposals = [
        _proposal("P001", "A", full_days=(_full(0, site="P-2"),)),
        _proposal(
            "P002",
            "B",
            full_days=(_full(0),),
            cells=(_cell(1, "E1-0", "roles"),),
        ),
        _proposal("P003", "C", full_days=(_full(0),)),
        _proposal(
            "P004",
            "D",
            full_days=(_full(0),),
            cells=(_cell(0, "E1-0", "roles"),),
        ),
        _proposal("P005", "E", full_days=(_full(0, site="EXT"),)),
    ]

    validated = await async_client.post(
        VALIDATE, json=_body(proposals), headers=clerk_admin_headers
    )
    preview = validated.json()
    assert preview["can_commit"] is True
    assert preview["counts"]["proposals"] == 5
    assert preview["counts"]["teachers"] == 5
    assert preview["counts"]["full_days"] == 5
    assert preview["counts"]["roles"] == 2

    committed = await async_client.post(COMMIT, json=_body(proposals), headers=clerk_admin_headers)
    assert committed.status_code == 201, committed.text
    rows = await _availability(db_session, org_id)
    expected = {
        "P001": {("P-2", 0): LESSONS_SCORE},
        "P002": {
            ("E1", 0): LESSONS_SCORE,
            ("E1", 1): LESSONS_SCORE,
            ("E1", 2): ROLES_SCORE,
        },
        "P003": {
            ("E1", 0): LESSONS_SCORE,
            ("E1", 1): LESSONS_SCORE,
            ("P-2", 0): LESSONS_SCORE,
        },
        "P004": {("E1", 0): ROLES_SCORE, ("E1", 1): LESSONS_SCORE},
        "P005": {("E1", 0): LESSONS_SCORE, ("E1", 1): LESSONS_SCORE},
    }
    for process, marks in expected.items():
        assert _marks_as_positions(rows, blocks, teachers[process].id) == marks
    assert len(rows) == sum(len(marks) for marks in expected.values())


async def test_total_mode_marks_the_union_of_all_grid_buildings_once(
    async_client: AsyncClient,
    db_session: AsyncSession,
    clerk_admin_headers: dict,
):
    org_id = await _org_id(db_session)
    await _setup_school(db_session, org_id)
    blocks = await _blocks_by_building(db_session, org_id)
    teacher = await _teacher(db_session, org_id, "P001", "Ana Exemplo")
    proposal = _proposal("P001", "TOTAL", mode="total")

    validated = await async_client.post(
        VALIDATE, json=_body([proposal]), headers=clerk_admin_headers
    )
    preview = validated.json()
    assert preview["can_commit"] is True
    assert preview["counts"]["total_mode"] == 1
    assert preview["counts"]["lessons"] == 0

    committed = await async_client.post(COMMIT, json=_body([proposal]), headers=clerk_admin_headers)
    assert committed.status_code == 201, committed.text
    rows = await _availability(db_session, org_id)
    expected_ids = {timeslot for timeslot, _day in (*blocks["E1"], *blocks["P-2"])}
    assert len(blocks["E1"]) == 8
    assert len(blocks["P-2"]) == 7
    assert len(expected_ids) == 15
    assert len(rows) == 15
    assert {timeslot for _t, timeslot, _w, _s in rows} == expected_ids
    assert {teacher_id for teacher_id, *_rest in rows} == {teacher.id}
    assert {(week, score) for _t, _ts, week, score in rows} == {(1, LESSONS_SCORE)}


async def test_marks_land_in_each_building_and_replace_the_whole_availability(
    async_client: AsyncClient,
    db_session: AsyncSession,
    clerk_admin_headers: dict,
):
    org_id = await _org_id(db_session)
    await _setup_school(db_session, org_id)
    blocks = await _blocks_by_building(db_session, org_id)
    sede, polo = blocks["E1"], blocks["P-2"]
    teacher = await _teacher(db_session, org_id, "P001", "Ana Exemplo")
    db_session.add_all(
        [
            models.Availability(
                organization_id=org_id,
                teacher_id=teacher.id,
                timeslot_id=sede[2][0],
                week=2,
                score=ADDITIONAL_SCORE,
            ),
            models.Availability(
                organization_id=org_id,
                teacher_id=teacher.id,
                timeslot_id=polo[1][0],
                week=1,
                score=ADDITIONAL_SCORE,
            ),
            models.TeacherLunchPreference(
                organization_id=org_id,
                teacher_id=teacher.id,
                weekday=1,
                week=2,
                start_time=time(13, 0),
            ),
        ]
    )
    teacher.availability_submitted = True
    teacher.availability_alternation_start = date(2026, 9, 1)
    await db_session.commit()
    proposal = _proposal(
        "P001",
        "P1",
        cells=(
            _cell(0, "E1-0", "main"),
            _cell(0, "P-2-0", "extra"),
        ),
        lunches=(_lunch(0, "E1", 12 * 60 + 30),),
    )

    validated = await async_client.post(
        VALIDATE, json=_body([proposal]), headers=clerk_admin_headers
    )
    assert validated.json()["counts"]["replaced"] == 1

    committed = await async_client.post(COMMIT, json=_body([proposal]), headers=clerk_admin_headers)
    assert committed.status_code == 201, committed.text
    assert await _availability(db_session, org_id) == sorted(
        [
            (teacher.id, sede[0][0], 1, LESSONS_SCORE),
            (teacher.id, polo[0][0], 1, ADDITIONAL_SCORE),
        ]
    )
    assert await _lunches(db_session, org_id) == [(teacher.id, 0, 1, time(12, 30))]
    assert await _teacher_flags(db_session, [teacher.id]) == [(True, None)]


async def test_one_bad_row_blocks_the_whole_import(
    async_client: AsyncClient,
    db_session: AsyncSession,
    clerk_admin_headers: dict,
):
    org_id = await _org_id(db_session)
    await _setup_school(db_session, org_id)
    first_teacher = await _teacher(db_session, org_id, "P001", "Ana Exemplo")
    second_teacher = await _teacher(db_session, org_id, "P002", "Bruno Exemplo")
    third_teacher = await _teacher(db_session, org_id, "P003", "Carla Exemplo")
    proposals = [
        _proposal("P001", "A", cells=(_cell(0, "E1-0", "main"),)),
        _proposal("P002", "B", cells=(_cell(0, "E1-1", "main"),)),
        _proposal("P003", "C", cells=(_cell(0, "E1-99", "main"),)),
    ]

    validated = await async_client.post(
        VALIDATE, json=_body(proposals), headers=clerk_admin_headers
    )
    preview = validated.json()
    assert preview["can_commit"] is False
    errors = [issue for issue in preview["issues"] if issue["severity"] == "error"]
    assert [(issue["code"], issue["line"]) for issue in errors] == [
        ("slot_position_out_of_range", 4)
    ]
    assert errors[0]["field"] == "payload.cells[0].slot"

    before = await _snapshot(
        db_session, org_id, [first_teacher.id, second_teacher.id, third_teacher.id]
    )
    refused = await async_client.post(COMMIT, json=_body(proposals), headers=clerk_admin_headers)
    assert refused.status_code == 422
    detail = refused.json()["detail"]
    assert detail["code"] == "bulk_import_validation_failed"
    assert detail["context"]["issues"][0]["line"] == 4
    assert (
        await _snapshot(db_session, org_id, [first_teacher.id, second_teacher.id, third_teacher.id])
        == before
    )


async def test_importing_the_same_file_twice_changes_nothing_the_second_time(
    async_client: AsyncClient,
    db_session: AsyncSession,
    clerk_admin_headers: dict,
):
    org_id = await _org_id(db_session)
    await _setup_school(db_session, org_id)
    teacher = await _teacher(db_session, org_id, "P001", "Ana Exemplo")
    proposal = _proposal(
        "P001",
        "P1",
        cells=(_cell(0, "E1-0", "main"),),
        lunches=(_lunch(0, "E1", 12 * 60),),
    )

    first = await async_client.post(COMMIT, json=_body([proposal]), headers=clerk_admin_headers)
    assert first.status_code == 201, first.text
    assert first.json()["changed_teachers"] == 1
    after_first = await _snapshot(db_session, org_id, [teacher.id])
    assert after_first["imports"] == 1

    second_validation = await async_client.post(
        VALIDATE, json=_body([proposal]), headers=clerk_admin_headers
    )
    assert second_validation.json()["counts"]["replaced"] == 1
    second = await async_client.post(COMMIT, json=_body([proposal]), headers=clerk_admin_headers)
    assert second.status_code == 201, second.text
    assert second.json()["changed_teachers"] == 0
    assert second.json()["message"] == "Nada mudou."
    after_second = await _snapshot(db_session, org_id, [teacher.id])

    assert after_second["availability"] == after_first["availability"]
    assert after_second["lunch"] == after_first["lunch"]
    assert after_second["flags"] == after_first["flags"]
    assert after_second["events"] == after_first["events"]
    assert after_second["version"] == after_first["version"]
    assert after_second["imports"] == after_first["imports"] + 1
    assert after_first["imports"] == 1


async def test_full_day_at_a_gridless_first_building_uses_the_first_building_with_a_grid(
    async_client: AsyncClient,
    db_session: AsyncSession,
    clerk_admin_headers: dict,
):
    org_id = await _org_id(db_session)
    await _seed_year_and_settings(db_session, org_id)
    first = await db_session.scalar(
        select(models.SchoolBuilding).where(models.SchoolBuilding.organization_id == org_id)
    )
    first.has_own_grid = False
    first.code = "SEDE"
    first.name = "Sede"
    grid_building = models.SchoolBuilding(
        organization_id=org_id,
        name="Polo",
        code="G1",
        has_own_grid=True,
        sort_order=1,
    )
    db_session.add(grid_building)
    await db_session.flush()
    await settings_service.save_and_regenerate_grid(
        db_session,
        org_id,
        _command(_bulk(days_of_week=[0, 1, 2, 3])),
        building_id=grid_building.id,
    )
    await db_session.commit()
    blocks = await _blocks_by_building(db_session, org_id)
    assert blocks["SEDE"] == []
    assert len(blocks["G1"]) == 8
    teacher = await _teacher(db_session, org_id, "P001", "Ana Exemplo")
    proposal = _proposal("P001", "P1", full_days=(_full(0, site="SEDE"),))

    committed = await async_client.post(COMMIT, json=_body([proposal]), headers=clerk_admin_headers)

    assert committed.status_code == 201, committed.text
    assert sorted(await _availability(db_session, org_id)) == sorted(
        [
            (teacher.id, blocks["G1"][0][0], 1, LESSONS_SCORE),
            (teacher.id, blocks["G1"][1][0], 1, LESSONS_SCORE),
        ]
    )


async def test_other_grid_version_week_one_marks_survive_and_week_two_marks_are_cleared(
    async_client: AsyncClient,
    db_session: AsyncSession,
    clerk_admin_headers: dict,
):
    org_id = await _org_id(db_session)
    await _setup_school(db_session, org_id)
    blocks = await _blocks_by_building(db_session, org_id)
    teacher = await _teacher(db_session, org_id, "P001", "Ana Exemplo")
    sede_id = await db_session.scalar(
        select(models.SchoolBuilding.id).where(
            models.SchoolBuilding.organization_id == org_id,
            models.SchoolBuilding.code == "E1",
        )
    )
    pending = models.GridVersion(
        organization_id=org_id,
        building_id=sede_id,
        effective_date=date(2027, 1, 4),
        state=models.GridVersionState.PENDING,
        configuration_json={"source": "future"},
    )
    db_session.add(pending)
    await db_session.flush()
    hidden = models.Timeslot(
        organization_id=org_id,
        grid_version_id=pending.id,
        day_of_week=0,
        start_time=time(11, 0),
        end_time=time(11, 50),
    )
    db_session.add(hidden)
    await db_session.flush()
    db_session.add_all(
        [
            models.Availability(
                organization_id=org_id,
                teacher_id=teacher.id,
                timeslot_id=hidden.id,
                week=1,
                score=LESSONS_SCORE,
            ),
            models.Availability(
                organization_id=org_id,
                teacher_id=teacher.id,
                timeslot_id=hidden.id,
                week=2,
                score=ADDITIONAL_SCORE,
            ),
        ]
    )
    await db_session.commit()
    proposal = _proposal("P001", "P1", cells=(_cell(0, "E1-0", "main"),))

    first = await async_client.post(COMMIT, json=_body([proposal]), headers=clerk_admin_headers)

    assert first.status_code == 201, first.text
    assert first.json()["changed_teachers"] == 1
    rows = await _availability(db_session, org_id)
    assert rows == sorted(
        [
            (teacher.id, blocks["E1"][0][0], 1, LESSONS_SCORE),
            (teacher.id, hidden.id, 1, LESSONS_SCORE),
        ]
    )
    events_after_first = await _events(db_session, org_id)
    assert await _imports(db_session, org_id) == 1

    validated = await async_client.post(
        VALIDATE, json=_body([proposal]), headers=clerk_admin_headers
    )
    assert validated.json()["can_commit"] is True
    second = await async_client.post(COMMIT, json=_body([proposal]), headers=clerk_admin_headers)

    assert second.status_code == 201, second.text
    assert second.json()["changed_teachers"] == 0
    assert second.json()["message"] == "Nada mudou."
    assert await _availability(db_session, org_id) == rows
    assert await _events(db_session, org_id) == events_after_first
    assert await _imports(db_session, org_id) == 2


async def test_another_organization_with_the_same_process_number_and_building_code_is_untouched(
    async_client: AsyncClient,
    db_session: AsyncSession,
    clerk_admin_headers: dict,
):
    org_a = await _org_id(db_session)
    await _setup_school(db_session, org_a)
    blocks_a = await _blocks_by_building(db_session, org_a)
    teacher_a = await _teacher(db_session, org_a, "P001", "Ana Exemplo")

    org_b, _ = await create_org_and_user(
        db_session,
        clerk_user_id="admin_b_s18",
        email="admin_b_s18@test.com",
        role="admin",
        clerk_org_id="org_school_b_s18",
    )
    await db_session.commit()
    await _setup_school(db_session, org_b.id)
    teacher_b = await _teacher(db_session, org_b.id, "P001", "Outra Ana")
    other_blocks = await _blocks_by_building(db_session, org_b.id)
    assert other_blocks["E1"][0][0] != blocks_a["E1"][0][0]

    proposal = _proposal("P001", "P1", cells=(_cell(0, "E1-0", "main"),))
    committed = await async_client.post(COMMIT, json=_body([proposal]), headers=clerk_admin_headers)
    assert committed.status_code == 201, committed.text
    assert await _availability(db_session, org_a) == [
        (teacher_a.id, blocks_a["E1"][0][0], 1, LESSONS_SCORE)
    ]
    assert await _availability(db_session, org_b.id) == []
    assert await _teacher_flags(db_session, [teacher_b.id]) == [(False, None)]
    assert await _imports(db_session, org_b.id) == 0


async def _stored_places(db_session: AsyncSession, organization_id: int) -> set[tuple]:
    """Stored marks as (building code, day_of_week, start_time, week, score)."""
    rows = await db_session.execute(
        select(
            models.SchoolBuilding.code,
            models.Timeslot.day_of_week,
            models.Timeslot.start_time,
            models.Availability.week,
            models.Availability.score,
        )
        .select_from(models.Availability)
        .join(models.Timeslot, models.Timeslot.id == models.Availability.timeslot_id)
        .join(models.GridVersion, models.GridVersion.id == models.Timeslot.grid_version_id)
        .join(models.SchoolBuilding, models.SchoolBuilding.id == models.GridVersion.building_id)
        .where(models.Availability.organization_id == organization_id)
    )
    return {tuple(row) for row in rows.all()}


async def test_each_mark_is_stored_on_its_own_weekday(
    async_client: AsyncClient,
    db_session: AsyncSession,
    clerk_admin_headers: dict,
):
    org_id = await _org_id(db_session)
    await _setup_school(db_session, org_id)
    teacher = await _teacher(db_session, org_id, "P001", "Ana Exemplo")
    proposal = _proposal(
        "P001",
        "A",
        cells=(
            _cell(0, "E1-1", "main"),
            _cell(0, "P-2-0", "roles"),
            _cell(2, "E1-1", "extra"),
            _cell(2, "P-2-0", "main"),
            _cell(4, "P-2-0", "extra"),
        ),
        full_days=(_full(3, site="E1"),),
        lunches=(_lunch(2, "E1", 12 * 60 + 30),),
    )

    committed = await async_client.post(COMMIT, json=_body([proposal]), headers=clerk_admin_headers)

    assert committed.status_code == 201, committed.text
    assert await _stored_places(db_session, org_id) == {
        ("E1", 0, time(9, 0), 1, LESSONS_SCORE),
        ("P-2", 0, time(14, 0), 1, ROLES_SCORE),
        ("E1", 2, time(9, 0), 1, ADDITIONAL_SCORE),
        ("P-2", 2, time(14, 0), 1, LESSONS_SCORE),
        ("E1", 3, time(8, 0), 1, LESSONS_SCORE),
        ("E1", 3, time(9, 0), 1, LESSONS_SCORE),
        ("P-2", 4, time(14, 0), 1, ADDITIONAL_SCORE),
    }
    assert await _lunches(db_session, org_id) == [(teacher.id, 2, 1, time(12, 30))]


async def test_a_tie_shows_mode_and_full_days_and_an_empty_full_day_blocks(
    async_client: AsyncClient,
    db_session: AsyncSession,
    clerk_admin_headers: dict,
):
    org_id = await _org_id(db_session)
    await _setup_school(db_session, org_id)
    await _teacher(db_session, org_id, "P001", "Ana Exemplo")
    await _teacher(db_session, org_id, "P002", "Bruno Exemplo")
    proposals = [
        _proposal("P001", "A", mode="total"),
        _proposal("P001", "B", full_days=(_full(0), _full(1))),
        _proposal("P002", "C", full_days=(_full(5, site="E1"),)),
    ]

    validated = await async_client.post(
        VALIDATE, json=_body(proposals), headers=clerk_admin_headers
    )

    assert validated.status_code == 200
    preview = validated.json()
    assert preview["can_commit"] is False
    [question] = preview["questions"]
    assert [(o["total_mode"], o["full_days"]) for o in question["options"]] == [
        (True, 0),
        (False, 2),
    ]
    assert [(i["code"], i["line"], i["field"]) for i in preview["issues"]] == [
        ("full_day_without_blocks", 4, "payload.fullDays[0].day")
    ]
