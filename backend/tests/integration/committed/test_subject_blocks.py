"""Subject block rules, subject flags and room equipment (Phase 4 S10, W16/W22)."""

import base64
from datetime import UTC, date, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import models
from app.config import settings
from app.core.error_catalog import PUBLIC_ERROR_CATALOG
from app.scheduler.domain.candidate import SchedulingStrategy
from app.scheduler.infrastructure.snapshot import load_snapshot
from app.services.scheduler_fingerprint_service import SchedulerFingerprintService
from tests._support.scheduler_v1 import seed_generatable_school
from tests.factories import room_type_ids

API = settings.API_V1_STR
BLOCK_FIELDS = (
    "is_technological",
    "block_min",
    "block_max",
    "block_day_max",
    "block_single_shift",
    "is_concentrated",
    "requires_computers",
)
UNSET = (False, None, None, None, False, False, False)
SUBJECT_HEADER = (
    "Nome da disciplina;Tipo de sala;Nome do módulo;Código do módulo;"
    "Horas do módulo;Ordem do módulo"
)
SUBJECT_BLOCK_HEADER = (
    ";Tecnológica;Mínimo de tempos seguidos;Máximo de tempos seguidos;"
    "Máximo de tempos por dia;Um só turno;Concentrada;Precisa de computadores"
)


def _blocks(subject: dict) -> tuple:
    return tuple(subject[field] for field in BLOCK_FIELDS)


def _csv(content: str) -> dict[str, str]:
    return {
        "filename": "ficheiro.csv",
        "content_base64": base64.b64encode(content.encode("utf-8")).decode("ascii"),
    }


async def _import(client: AsyncClient, headers: dict, **files: str):
    return await client.post(
        f"{API}/imports/commit",
        json={"files": {name: _csv(content) for name, content in files.items()}},
        headers=headers,
    )


async def _subjects_by_name(client: AsyncClient, headers: dict) -> dict[str, dict]:
    response = await client.get(f"{API}/subjects/", headers=headers)
    assert response.status_code == 200, response.text
    return {item["name"]: item for item in response.json()}


async def _create_subject(client: AsyncClient, headers: dict, name: str, **fields) -> dict:
    response = await client.post(f"{API}/subjects/", json={"name": name, **fields}, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


async def _org_id(db_session: AsyncSession) -> int:
    return await db_session.scalar(
        select(models.Organization.id).where(models.Organization.clerk_org_id == "org_test_001")
    )


async def _create_course(client: AsyncClient, headers: dict, abbreviation: str) -> int:
    response = await client.post(
        f"{API}/courses/",
        json={"name": f"Curso {abbreviation}", "abbreviation": abbreviation},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    return response.json()["id"]


async def test_csv_without_the_new_columns_keeps_existing_rows_and_uses_no_rules(
    async_client: AsyncClient, clerk_admin_headers: dict
):
    existing = await _create_subject(
        async_client, clerk_admin_headers, "Desenho", is_concentrated=True, block_max=3
    )

    response = await _import(
        async_client,
        clerk_admin_headers,
        subjects=f"{SUBJECT_HEADER}\r\nPintura;Normal;Cores;M1;30;1\r\n",
        rooms="Nome da sala;Tipo de sala;Capacidade\r\nSala Azul;Normal;20\r\n",
    )

    assert response.status_code == 201, response.text
    subjects = await _subjects_by_name(async_client, clerk_admin_headers)
    assert subjects["Desenho"] == existing
    assert _blocks(subjects["Pintura"]) == UNSET
    rooms = (await async_client.get(f"{API}/rooms/", headers=clerk_admin_headers)).json()
    assert [(room["computers"], room["course_ids"]) for room in rooms] == [(0, [])]


async def test_csv_with_the_new_columns_stores_exact_values(
    async_client: AsyncClient, clerk_admin_headers: dict
):
    existing_course = await _create_course(async_client, clerk_admin_headers, "MEC")

    response = await _import(
        async_client,
        clerk_admin_headers,
        subjects=(
            f"{SUBJECT_HEADER}{SUBJECT_BLOCK_HEADER}\r\n"
            "Torno;Normal;Peças;M1;30;1;Sim;;;;;;Não\r\n"
            "Solda;Normal;Arco;S1;30;1;Sim;;;;Não;;\r\n"
            "Redes;Normal;Cabos;R1;30;1;Sim;1;3;5;Não;Sim;Sim\r\n"
            "Redes;Normal;Encaminhamento;R2;30;2;;;;;;;\r\n"
            "Inglês;Normal;Verbos;I1;30;1;;;2;;;;\r\n"
        ),
        rooms=(
            "Nome da sala;Tipo de sala;Capacidade;Computadores;Cursos\r\n"
            "Laboratório de Redes;Normal;20;12;inf, MEC\r\n"
            "Oficina;Normal;20;;\r\n"
        ),
        courses=(
            "Sigla do curso;Nome do curso;Nome da turma;Ano escolar;Ano de início;"
            "Ano de fim;Número de alunos;Sala da turma\r\n"
            "INF;Informática;10.º A;10;2025;2028;20;\r\n"
        ),
    )

    assert response.status_code == 201, response.text
    subjects = await _subjects_by_name(async_client, clerk_admin_headers)
    assert _blocks(subjects["Torno"]) == (True, 2, 4, 4, True, False, False)
    assert _blocks(subjects["Solda"]) == (True, 2, 4, 4, False, False, False)
    assert _blocks(subjects["Redes"]) == (True, 1, 3, 5, False, True, True)
    assert _blocks(subjects["Inglês"]) == (False, None, 2, None, False, False, False)
    courses = (await async_client.get(f"{API}/courses/", headers=clerk_admin_headers)).json()
    imported_course = next(item["id"] for item in courses if item["abbreviation"] == "INF")
    rooms = {
        room["name"]: (room["computers"], room["course_ids"])
        for room in (await async_client.get(f"{API}/rooms/", headers=clerk_admin_headers)).json()
    }
    assert rooms == {
        "Laboratório de Redes": (12, sorted([existing_course, imported_course])),
        "Oficina": (0, []),
    }


async def test_csv_rejects_bad_block_and_room_cells(
    async_client: AsyncClient, clerk_admin_headers: dict
):
    response = await async_client.post(
        f"{API}/imports/validate",
        json={
            "files": {
                "subjects": _csv(
                    f"{SUBJECT_HEADER}{SUBJECT_BLOCK_HEADER}\r\n"
                    "Torno;Normal;Peças;M1;30;1;Talvez;5;4;;;;\r\n"
                ),
                "rooms": _csv(
                    "Nome da sala;Tipo de sala;Capacidade;Computadores;Cursos\r\n"
                    "Sala Azul;Normal;20;-1;XYZ\r\n"
                ),
            }
        },
        headers=clerk_admin_headers,
    )

    assert response.status_code == 200, response.text
    assert response.json()["can_commit"] is False
    assert {
        (item["resource"], item["field"], item["code"]) for item in response.json()["issues"]
    } == {
        ("subjects", "is_technological", "value_invalid"),
        ("subjects", "block_min", "block_rule_invalid"),
        ("rooms", "computers", "value_invalid"),
        ("rooms", "courses", "course_not_found"),
    }


async def test_marking_three_subjects_at_once_changes_only_the_fields_sent(
    async_client: AsyncClient, clerk_admin_headers: dict
):
    ids = [
        (await _create_subject(async_client, clerk_admin_headers, name, is_concentrated=True))["id"]
        for name in ("Torno", "Fresa", "Solda")
    ]

    response = await async_client.patch(
        f"{API}/subjects/block-settings",
        json={
            "subject_ids": ids,
            "is_technological": True,
            "block_min": 2,
            "block_max": 4,
            "block_day_max": 4,
            "block_single_shift": True,
        },
        headers=clerk_admin_headers,
    )

    assert response.status_code == 200, response.text
    assert [item["id"] for item in response.json()] == ids
    subjects = await _subjects_by_name(async_client, clerk_admin_headers)
    assert [_blocks(subjects[name]) for name in ("Torno", "Fresa", "Solda")] == [
        (True, 2, 4, 4, True, True, False)
    ] * 3


async def test_marking_with_a_foreign_subject_changes_nothing(
    async_client: AsyncClient,
    db_session: AsyncSession,
    clerk_admin_headers: dict,
):
    mine = await _create_subject(async_client, clerk_admin_headers, "Torno")
    other_org = models.Organization(name="Outra", clerk_org_id="org_other_blocks")
    db_session.add(other_org)
    await db_session.flush()
    foreign_type = models.SchoolRoomType(organization_id=other_org.id, name="Normal")
    db_session.add(foreign_type)
    await db_session.flush()
    foreign = models.Subject(
        organization_id=other_org.id, name="Alheia", room_type_id=foreign_type.id
    )
    db_session.add(foreign)
    await db_session.commit()

    response = await async_client.patch(
        f"{API}/subjects/block-settings",
        json={"subject_ids": [mine["id"], foreign.id], "is_technological": True},
        headers=clerk_admin_headers,
    )

    assert response.status_code == 404
    assert (await _subjects_by_name(async_client, clerk_admin_headers))["Torno"] == mine
    await db_session.refresh(foreign)
    assert foreign.is_technological is False


async def test_invalid_block_order_is_refused_with_a_portuguese_message(
    async_client: AsyncClient, clerk_admin_headers: dict
):
    message = PUBLIC_ERROR_CATALOG["SUBJECT_BLOCK_ORDER"]["message"]
    assert message.startswith("O mínimo de horas seguidas")
    subject = await _create_subject(async_client, clerk_admin_headers, "Torno", block_max=3)
    cases = (
        ("post", "/subjects/", {"name": "Fresa", "block_min": 5, "block_max": 4}),
        ("patch", f"/subjects/{subject['id']}", {"block_min": 5, "block_max": 4}),
        # Each request is valid alone; the stored maximum of 3 makes the result invalid.
        ("patch", f"/subjects/{subject['id']}", {"block_min": 4}),
        ("patch", "/subjects/block-settings", {"subject_ids": [subject["id"]], "block_min": 4}),
    )

    for method, path, body in cases:
        response = await async_client.request(
            method.upper(), f"{API}{path}", json=body, headers=clerk_admin_headers
        )
        assert response.status_code == 422, (path, body, response.text)
        assert response.json()["detail"]["message"] == message, (path, body)

    out_of_range = await async_client.post(
        f"{API}/subjects/",
        json={"name": "Solda", "block_day_max": 13},
        headers=clerk_admin_headers,
    )
    assert out_of_range.status_code == 422
    assert (
        out_of_range.json()["detail"]["message"]
        == (PUBLIC_ERROR_CATALOG["SUBJECT_BLOCK_RANGE"]["message"])
    )
    assert list(await _subjects_by_name(async_client, clerk_admin_headers)) == ["Torno"]


async def test_room_keeps_computers_and_courses_and_course_deletion_removes_the_link(
    async_client: AsyncClient, clerk_admin_headers: dict
):
    kept = await _create_course(async_client, clerk_admin_headers, "INF")
    removed = await _create_course(async_client, clerk_admin_headers, "MEC")
    types = await room_type_ids(async_client, clerk_admin_headers)

    created = await async_client.post(
        f"{API}/rooms/",
        json={
            "name": "Sala Azul",
            "room_type_id": types["normal"],
            "computers": 8,
            "course_ids": [removed, kept, kept],
        },
        headers=clerk_admin_headers,
    )
    assert created.status_code == 200, created.text
    assert (created.json()["computers"], created.json()["course_ids"]) == (8, [kept, removed])
    room_url = f"{API}/rooms/{created.json()['id']}"

    renamed = await async_client.patch(
        room_url, json={"name": "Sala Verde"}, headers=clerk_admin_headers
    )
    assert (renamed.json()["computers"], renamed.json()["course_ids"]) == (8, [kept, removed])

    unknown = await async_client.patch(
        room_url, json={"course_ids": [kept, 999999]}, headers=clerk_admin_headers
    )
    assert unknown.status_code == 404

    deletion = await async_client.delete(f"{API}/courses/{removed}", headers=clerk_admin_headers)
    assert deletion.status_code == 200, deletion.text
    rooms = (await async_client.get(f"{API}/rooms/", headers=clerk_admin_headers)).json()
    assert [(room["name"], room["course_ids"]) for room in rooms] == [("Sala Verde", [kept])]

    emptied = await async_client.patch(
        room_url, json={"course_ids": [], "computers": 0}, headers=clerk_admin_headers
    )
    assert (emptied.json()["computers"], emptied.json()["course_ids"]) == (0, [])


@pytest.mark.filterwarnings("error::sqlalchemy.exc.SAWarning")
async def test_deleting_a_room_with_courses_removes_its_links(
    async_client: AsyncClient, clerk_admin_headers: dict, db_session: AsyncSession
):
    course = await _create_course(async_client, clerk_admin_headers, "INF")
    types = await room_type_ids(async_client, clerk_admin_headers)
    created = await async_client.post(
        f"{API}/rooms/",
        json={"name": "Sala Azul", "room_type_id": types["normal"], "course_ids": [course]},
        headers=clerk_admin_headers,
    )
    assert created.status_code == 200, created.text

    deletion = await async_client.delete(
        f"{API}/rooms/{created.json()['id']}", headers=clerk_admin_headers
    )

    assert deletion.status_code == 200, deletion.text
    assert (await db_session.scalars(select(models.RoomCourse.id))).all() == []


async def test_block_and_equipment_changes_are_recorded_for_the_scheduler(
    async_client: AsyncClient, db_session: AsyncSession, clerk_admin_headers: dict
):
    subject = await _create_subject(async_client, clerk_admin_headers, "Torno")
    types = await room_type_ids(async_client, clerk_admin_headers)
    room = (
        await async_client.post(
            f"{API}/rooms/",
            json={"name": "Sala Azul", "room_type_id": types["normal"]},
            headers=clerk_admin_headers,
        )
    ).json()
    organization_id = await _org_id(db_session)
    year = models.SchedulerSchoolYear(
        organization_id=organization_id,
        label="2025/2026",
        start_date=date(2025, 9, 1),
        hard_end_date=date(2026, 7, 15),
        timezone="Europe/Lisbon",
    )
    db_session.add(year)
    await db_session.flush()
    db_session.add(
        models.SchedulerSchoolYearState(organization_id=organization_id, school_year_id=year.id)
    )
    await db_session.commit()

    await async_client.patch(
        f"{API}/subjects/block-settings",
        json={"subject_ids": [subject["id"]], "requires_computers": True},
        headers=clerk_admin_headers,
    )
    await async_client.patch(
        f"{API}/rooms/{room['id']}", json={"computers": 4}, headers=clerk_admin_headers
    )

    events = (
        await db_session.scalars(
            select(models.SchedulerStateVersionEvent).order_by(models.SchedulerStateVersionEvent.id)
        )
    ).all()
    assert [
        (
            event.entity_type,
            event.before_metadata_json.get("requires_computers"),
            event.after_metadata_json.get("requires_computers"),
            event.before_metadata_json.get("computers"),
            event.after_metadata_json.get("computers"),
        )
        for event in events
    ] == [
        ("SUBJECT_DEMAND", False, True, None, None),
        ("ROOM", None, None, 0, 4),
    ]


async def test_subject_blocks_and_an_exception_reach_the_snapshot_and_the_fingerprint(
    async_client: AsyncClient, db_session: AsyncSession
):
    """Phase 4 S11: the engine reads what the API stored."""
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="p4s11_blocks",
        clerk_org_id="p4s11_org_blocks",
        module_minutes=300,
    )
    await db_session.commit()
    headers = {"Authorization": "Bearer test_p4s11_blocks"}
    service = SchedulerFingerprintService(db_session)

    async def state():
        bundle = await load_snapshot(
            db_session,
            seed.organization.id,
            strategy=SchedulingStrategy.COMPLETE_GENERATION,
            now_utc=datetime(2026, 9, 1, tzinfo=UTC),
            school_year_id=seed.year.id,
        )
        fingerprint = await service.generation_input_fingerprint(
            seed.organization.id,
            seed.year.id,
            models.ScheduleGenerationStrategy.COMPLETE_GENERATION,
        )
        return bundle.snapshot, bundle.digest, fingerprint.value

    plain, plain_digest, plain_fingerprint = await state()
    assert plain.school_rules is None
    subject_id = plain.assignments[0].subject_id
    assignment_id = plain.assignments[0].assignment_id

    changed = await async_client.patch(
        f"{API}/subjects/block-settings",
        json={"subject_ids": [subject_id], "block_min": 2, "block_max": 4},
        headers=headers,
    )
    assert changed.status_code == 200, changed.text
    with_blocks, blocks_digest, blocks_fingerprint = await state()

    assert blocks_digest != plain_digest
    assert blocks_fingerprint != plain_fingerprint
    day = date(2026, 9, 14)
    limits = with_blocks.school_rules.block_rules.limits_on(assignment_id, day)
    assert (limits.block_min, limits.block_max) == (2, 4)
    subject = await db_session.get(models.Subject, subject_id)
    assert [row.subject_name for row in with_blocks.school_rules.block_rules.shapes] == [
        subject.name
    ]

    created = await async_client.post(
        f"{API}/school-rules",
        json={
            "kind": "BLOCK_EXCEPTION",
            "targets": [{"kind": "teacher", "id": plain.assignments[0].teacher_id}],
            "dates": [day.isoformat()],
            "params": {"block_max": 7},
        },
        headers=headers,
    )
    assert created.status_code == 201, created.text
    with_exception, exception_digest, exception_fingerprint = await state()

    assert exception_digest != blocks_digest
    assert exception_fingerprint != blocks_fingerprint
    rules = with_exception.school_rules.block_rules
    assert rules.limits_on(assignment_id, day).block_max == 7
    assert rules.limits_on(assignment_id, day + timedelta(days=1)).block_max == 4
