"""Phase 4 S14b: room rules and computers in preflight and readiness."""

from __future__ import annotations

import pytest
from sqlalchemy import event

from app import models
from app.scheduler.domain.school_rules import RuleKind, rule_sentence
from app.scheduler.infrastructure.rule_translation import load_school_rules, load_target_directory
from app.services.preflight_service import PreflightService
from app.services.school_readiness_service import SchoolReadinessService
from tests._support.scheduler_v1 import seed_generatable_school

pytestmark = pytest.mark.postgresql


async def _school(db_session, suffix: str):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id=f"p4_s14b_{suffix}",
        clerk_org_id=f"p4_s14b_org_{suffix}",
    )
    db_session.add(
        models.OrganizationSettings(
            organization_id=seed.organization.id,
            school_start_date=seed.year.start_date,
            school_hard_end_date=seed.year.hard_end_date,
        )
    )
    await db_session.execute(
        models.teacher_subject_link.insert().values(
            organization_id=seed.organization.id,
            teacher_id=seed.assignment.teacher_id,
            subject_id=seed.subject.id,
        )
    )
    await db_session.commit()
    return seed


async def _add_rule(db_session, seed, kind: str, *, rooms=(), teachers=()):
    targets = [
        *(
            models.SchoolRuleTarget(organization_id=seed.organization.id, room_id=room_id)
            for room_id in rooms
        ),
        *(
            models.SchoolRuleTarget(organization_id=seed.organization.id, teacher_id=teacher_id)
            for teacher_id in teachers
        ),
    ]
    rule = models.SchoolRule(
        organization_id=seed.organization.id,
        kind=kind,
        strength="HARD",
        target_count=len(targets),
        targets=targets,
    )
    db_session.add(rule)
    await db_session.flush()
    return rule


async def _room_rule_sentence(db_session, seed) -> str:
    rules = await load_school_rules(db_session, seed.organization.id)
    rule = next(row for row in rules if row.kind is RuleKind.ROOM_REQUIRED)
    directory = await load_target_directory(db_session, seed.organization.id, (rule,))
    names = {key: info.name for key, info in directory.items()}
    return rule_sentence(rule, names)


async def test_preflight_warns_without_blocking_when_a_computer_subject_has_no_computer_room(
    db_session,
):
    seed = await _school(db_session, "computers")
    seed.subject.requires_computers = True
    seed.room.computers = 0
    await db_session.commit()

    report = await PreflightService(db_session).evaluate(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        resolve_fingerprint=False,
    )

    warnings = [
        issue
        for issue in report.issues
        if issue.code == "SUBJECT_WITHOUT_COMPUTERS" and issue.severity == "WARNING"
    ]
    assert warnings
    assert all(issue.route == "/rooms" for issue in warnings)
    assert [issue.code for issue in report.issues if issue.severity == "BLOCKER"] == []
    assert report.status == "READY_WITH_WARNINGS"


async def test_preflight_warns_with_the_rule_sentence_when_the_required_room_is_too_small(
    db_session,
):
    seed = await _school(db_session, "too_small")
    small = models.Room(
        organization_id=seed.organization.id,
        name="Sala Pequena",
        capacity=10,
        room_type_id=seed.subject.room_type_id,
        building_id=seed.room.building_id,
    )
    db_session.add(small)
    await db_session.flush()
    await _add_rule(
        db_session,
        seed,
        "ROOM_REQUIRED",
        rooms=(small.id,),
        teachers=(seed.assignment.teacher_id,),
    )
    await db_session.commit()
    expected = await _room_rule_sentence(db_session, seed)

    report = await PreflightService(db_session).evaluate(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        resolve_fingerprint=False,
    )

    assert [issue.code for issue in report.issues if issue.severity == "BLOCKER"] == []
    assert report.status == "READY_WITH_WARNINGS"
    warnings = [issue for issue in report.issues if issue.code == "ROOM_RULE"]
    assert warnings
    assert any(
        issue.message == f"A turma {seed.class_.name} / {seed.subject.name} pode ficar sem sala "
        f"por causa desta regra: {expected}"
        for issue in warnings
    )
    assert all(issue.severity == "WARNING" and issue.route == "/rooms" for issue in warnings)


async def test_preflight_warns_with_the_rule_sentence_when_the_required_room_is_elsewhere(
    db_session,
):
    seed = await _school(db_session, "elsewhere")
    other = models.SchoolBuilding(
        organization_id=seed.organization.id,
        name="Polo",
        code="POLO",
        sort_order=2,
        has_own_grid=False,
    )
    db_session.add(other)
    await db_session.flush()
    elsewhere = models.Room(
        organization_id=seed.organization.id,
        name="Sala Polo",
        capacity=30,
        room_type_id=seed.subject.room_type_id,
        building_id=other.id,
    )
    db_session.add(elsewhere)
    await db_session.flush()
    await _add_rule(
        db_session,
        seed,
        "ROOM_REQUIRED",
        rooms=(elsewhere.id,),
        teachers=(seed.assignment.teacher_id,),
    )
    await db_session.commit()
    expected = await _room_rule_sentence(db_session, seed)

    report = await PreflightService(db_session).evaluate(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        resolve_fingerprint=False,
    )

    assert [issue.code for issue in report.issues if issue.severity == "BLOCKER"] == []
    warnings = [issue for issue in report.issues if issue.code == "ROOM_RULE"]
    assert warnings
    assert any(
        issue.message == f"A turma {seed.class_.name} / {seed.subject.name} pode ficar sem sala "
        f"por causa desta regra: {expected}"
        for issue in warnings
    )
    assert all(issue.severity == "WARNING" and issue.route == "/rooms" for issue in warnings)


async def test_preflight_reads_school_rule_table_once_with_an_active_rule(db_session):
    seed = await _school(db_session, "single_rule_read")
    await _add_rule(
        db_session,
        seed,
        "ROOM_REQUIRED",
        rooms=(seed.room.id,),
        teachers=(seed.assignment.teacher_id,),
    )
    await db_session.commit()
    statements: list[str] = []
    engine = db_session.get_bind()

    def record(_connection, _cursor, statement, _parameters, _context, _many):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        await PreflightService(db_session).evaluate(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            resolve_fingerprint=False,
        )
    finally:
        event.remove(engine, "before_cursor_execute", record)

    rule_reads = [
        statement
        for statement in statements
        if statement.lstrip().lower().startswith("select school_rule.")
    ]
    assert len(rule_reads) == 1


async def test_readiness_keeps_type_seats_and_home_room_when_computers_are_missing(db_session):
    seed = await _school(db_session, "readiness")
    seed.subject.requires_computers = True
    seed.room.computers = 0
    await db_session.commit()

    report = await SchoolReadinessService(db_session).evaluate_bases(
        seed.organization.id, resolve_fingerprint=False
    )

    assert report.depth == 6
    assert report.complete is True
    assert "COMPATIBLE_ROOM_REQUIRED" not in {issue.code for issue in report.issues}
