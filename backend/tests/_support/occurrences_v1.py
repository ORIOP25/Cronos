"""Shared seeding helpers for occurrence integration tests."""

from __future__ import annotations

from sqlalchemy import select

from app import schemas
from app.scheduler.infrastructure import occurrences as occurrences_v1
from app.scheduler.infrastructure.models import SchedulerLessonV1
from app.scheduler.infrastructure.operations import record_lesson_log
from tests._support.scheduler_v1 import MOMENT, V1Seed, seed_generatable_school


async def _school(db_session, *, suffix: str = "", minutes: int = 100) -> V1Seed:
    return await seed_generatable_school(
        db_session,
        clerk_user_id=f"w09_occ_a{suffix}",
        clerk_org_id=f"w09_occ_org{suffix}",
        module_minutes=minutes,
    )


async def _lessons(db_session, seed: V1Seed) -> list[SchedulerLessonV1]:
    return list(
        (
            await db_session.scalars(
                select(SchedulerLessonV1)
                .where(SchedulerLessonV1.organization_id == seed.organization.id)
                .order_by(SchedulerLessonV1.school_date, SchedulerLessonV1.id)
            )
        ).all()
    )


async def _occurrence(db_session, seed: V1Seed, lesson: SchedulerLessonV1) -> None:
    await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=lesson.id,
        status="OCCURRENCE",
        summary="Falta registada.",
        notes=None,
        now_utc=MOMENT,
        planning_relevant=True,
    )
    await db_session.commit()


async def _decide(db_session, seed: V1Seed, item, status, *, now, **extra):
    decided = await occurrences_v1.update_occurrence(
        db_session,
        seed.organization.id,
        item["id"],
        schemas.LessonOccurrenceUpdate(status=status, version=item["version"], **extra),
        decided_by_membership_id=seed.membership.id,
        now_utc=now,
    )
    await db_session.commit()
    return decided
