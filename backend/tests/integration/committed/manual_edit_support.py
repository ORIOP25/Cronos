"""A small published timetable for the tests of the edits by hand.

Lessons last 60 minutes, on a grid from Monday to Friday at 9, 10, 11 and 12. The clock
is Monday, 2 November 2026, 07:00 in Lisbon; the lessons are in the weeks after it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta

import pytest
from sqlalchemy import select

from app import models
from app.scheduler.infrastructure.models import (
    CurricularAssignment,
    CurricularDebt,
    CurricularRequirement,
    SchedulerLessonLogV1,
    SchedulerLessonSliceV1,
    SchedulerLessonV1,
    SchedulerRecoveryReservationV1,
    SchedulerVersionUnplacedV1,
    SchedulerVersionV1,
)
from tests._support.db_fixtures import create_teacher_profile
from tests._support.scheduler_v1 import (
    V1Seed,
    add_class_sharing_subject,
    add_lesson,
    add_version,
    seed_v1_assignment,
)

NOW = datetime(2026, 11, 2, 7, 0, tzinfo=UTC)
MONDAY = date(2026, 11, 9)
HOURS = (9, 10, 11, 12)
URL = "/api/v1/lesson-edits"


@pytest.fixture(autouse=True)
def frozen_clock(monkeypatch):
    """The endpoints read the clock of the scenario."""
    from app.api.v1.endpoints import lesson_edits

    monkeypatch.setattr(lesson_edits, "_now", lambda: NOW)


@dataclass
class School:
    db: object
    seed: V1Seed
    admin: str
    version: SchedulerVersionV1 = None
    modules: dict[int, list[tuple[int, int]]] = field(default_factory=dict)

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer test_{self.admin}"}

    async def subject(self, name: str, *, modules=(120,), class_id=None, teacher_id=None):
        """Another subject of the class, with its own teacher."""
        org = self.seed.organization.id
        class_id = class_id or self.seed.class_.id
        subject = models.Subject(
            name=name, organization_id=org, room_type_id=self.seed.subject.room_type_id
        )
        self.db.add(subject)
        await self.db.flush()
        if teacher_id is None:
            teacher_id = (await create_teacher_profile(self.db, organization_id=org)).id
        assignment = CurricularAssignment(
            organization_id=org,
            school_year_id=self.seed.year.id,
            class_id=class_id,
            subject_id=subject.id,
            teacher_id=teacher_id,
        )
        link = models.ClassSubjectLink(
            organization_id=org,
            class_id=class_id,
            subject_id=subject.id,
            grade_level=10,
            teacher_id=teacher_id,
        )
        self.db.add_all((assignment, link))
        await self.db.flush()
        self.modules[assignment.id] = []
        for minutes in modules:
            await self.module(assignment, link.id, minutes)
        return assignment

    async def module(self, assignment, link_id: int, minutes: int) -> int:
        org = self.seed.organization.id
        order = len(self.modules[assignment.id])
        module = models.Module(
            organization_id=org,
            subject_id=assignment.subject_id,
            name=f"M{order + 1}",
            required_minutes=minutes,
            order=order,
        )
        self.db.add(module)
        await self.db.flush()
        self.db.add(
            CurricularRequirement(
                organization_id=org,
                assignment_id=assignment.id,
                module_id=module.id,
                sequence=order + 1,
                required_minutes=minutes,
            )
        )
        await self.db.execute(
            models.class_subject_module.insert().values(
                organization_id=org, class_subject_link_id=link_id, module_id=module.id
            )
        )
        await self.db.flush()
        self.modules[assignment.id].append((module.id, minutes))
        return module.id

    async def room(self, name: str) -> models.Room:
        room = models.Room(
            name=name,
            capacity=30,
            organization_id=self.seed.organization.id,
            room_type_id=self.seed.room.room_type_id,
        )
        self.db.add(room)
        await self.db.flush()
        return room

    async def lesson(
        self, key: int, day: date, hour: int, *, assignment=None, room=None, credit: int = 60
    ) -> SchedulerLessonV1:
        start = datetime.combine(day, time(hour), tzinfo=UTC)
        return await add_lesson(
            self.db,
            self.seed,
            self.version,
            stable_key=str(key),
            school_date=day,
            start=start,
            end=start + timedelta(minutes=60),
            credit_minutes=credit,
            room_id=(room or self.seed.room).id,
            assignment_id=(assignment or self.seed.assignment).id,
        )

    async def debt(self, origin: str, minutes: int = 60) -> CurricularDebt:
        debt = CurricularDebt(
            organization_id=self.seed.organization.id,
            assignment_id=self.seed.assignment.id,
            origin=origin,
            origin_revision=1,
            origin_date=MONDAY - timedelta(days=14),
            created_minutes=minutes,
            author_membership_id=self.seed.membership.id,
            reason="Falta",
            recorded_at=NOW,
        )
        self.db.add(debt)
        await self.db.flush()
        return debt

    async def recover(self, lesson: SchedulerLessonV1, debt: CurricularDebt) -> None:
        self.db.add(
            SchedulerRecoveryReservationV1(
                organization_id=self.seed.organization.id,
                school_year_id=self.seed.year.id,
                version_id=self.version.id,
                assignment_id=lesson.assignment_id,
                lesson_id=lesson.id,
                debt_id=debt.id,
                minutes=60,
            )
        )
        await self.db.flush()

    async def recovered(self) -> dict[str, int]:
        """``stable key -> minutes of debt that the lesson recovers``."""
        await self.db.commit()
        rows = await self.db.execute(
            select(SchedulerLessonV1.stable_key, SchedulerRecoveryReservationV1.minutes).join(
                SchedulerLessonV1,
                SchedulerLessonV1.id == SchedulerRecoveryReservationV1.lesson_id,
            )
        )
        return dict(rows.all())

    async def miss(self, lesson: SchedulerLessonV1, *, status: str = "OCCURRENCE") -> None:
        """The teacher was absent: the lesson has a record and gives nothing."""
        self.db.add(
            SchedulerLessonLogV1(
                organization_id=self.seed.organization.id,
                school_year_id=self.seed.year.id,
                lesson_id=lesson.id,
                status=status,
                logged_by_membership_id=self.seed.membership.id,
                logged_at=NOW,
                created_at=NOW,
                updated_at=NOW,
            )
        )
        await self.db.flush()

    async def publish(self) -> None:
        """Give the modules out in order, and store what no lesson gives as unplaced."""
        org, year = self.seed.organization.id, self.seed.year.id
        for assignment_id, modules in self.modules.items():
            left = [[module_id, 0, minutes] for module_id, minutes in modules]
            unit_key = f"A:{assignment_id}"
            for lesson in await self.db.scalars(
                select(SchedulerLessonV1)
                .where(
                    SchedulerLessonV1.version_id == self.version.id,
                    SchedulerLessonV1.assignment_id == assignment_id,
                )
                .order_by(SchedulerLessonV1.starts_at)
            ):
                credit = lesson.credit_minutes
                unit_key = lesson.teaching_unit_key or unit_key
                for item in left:
                    given = min(credit, item[2])
                    if given:
                        self.db.add(
                            SchedulerLessonSliceV1(
                                organization_id=org,
                                school_year_id=year,
                                lesson_id=lesson.id,
                                module_id=item[0],
                                offset_minutes=item[1],
                                minutes=given,
                            )
                        )
                        item[1] += given
                        item[2] -= given
                        credit -= given
            for module_id, _given, minutes in left:
                if minutes:
                    self.db.add(
                        SchedulerVersionUnplacedV1(
                            organization_id=org,
                            school_year_id=year,
                            version_id=self.version.id,
                            assignment_id=assignment_id,
                            teaching_unit_key=unit_key,
                            module_id=module_id,
                            unplaced_minutes=minutes,
                            cause_code="INSUFFICIENT_CLASS_TIME",
                            created_at=NOW,
                        )
                    )
        self.seed.state.active_schedule_version_id = str(self.version.id)
        self.seed.state.school_year_publication_state = models.SchoolYearPublicationState.PUBLISHED
        await self.db.commit()

    # -------------------------------------------------------------- what the base holds

    async def timetable(self) -> dict[str, tuple]:
        """``stable key -> (day, hour, room, assignments, minutes of each module)``."""
        await self.db.commit()
        found: dict[str, tuple] = {}
        for lesson in await self.db.scalars(
            select(SchedulerLessonV1)
            .where(SchedulerLessonV1.version_id == self.version.id)
            .order_by(SchedulerLessonV1.assignment_id)
            .execution_options(populate_existing=True)
        ):
            slices = (
                await self.db.execute(
                    select(
                        SchedulerLessonSliceV1.module_id,
                        SchedulerLessonSliceV1.offset_minutes,
                        SchedulerLessonSliceV1.minutes,
                    )
                    .where(SchedulerLessonSliceV1.lesson_id == lesson.id)
                    .order_by(SchedulerLessonSliceV1.offset_minutes)
                )
            ).all()
            before = found.get(lesson.stable_key, (None, None, None, ()))[3]
            found[lesson.stable_key] = (
                lesson.school_date,
                lesson.starts_at.astimezone(UTC).hour,
                lesson.room_id,
                (*before, lesson.assignment_id),
                [tuple(row) for row in slices],
            )
        return found

    async def unplaced(self) -> dict[tuple[int, int], tuple[int, str]]:
        await self.db.commit()
        rows = await self.db.scalars(
            select(SchedulerVersionUnplacedV1)
            .where(SchedulerVersionUnplacedV1.version_id == self.version.id)
            .execution_options(populate_existing=True)
        )
        return {
            (row.assignment_id, row.module_id): (row.unplaced_minutes, row.cause_code)
            for row in rows
        }

    async def events(self) -> list[models.SchedulerStateVersionEvent]:
        await self.db.commit()
        return list(
            await self.db.scalars(
                select(models.SchedulerStateVersionEvent)
                .where(
                    models.SchedulerStateVersionEvent.organization_id == self.seed.organization.id,
                    models.SchedulerStateVersionEvent.entity_type == "SCHEDULE_LESSON",
                )
                .order_by(models.SchedulerStateVersionEvent.id)
            )
        )

    async def id_of(self, key: int) -> int:
        await self.db.commit()
        return await self.db.scalar(
            select(SchedulerLessonV1.id)
            .where(
                SchedulerLessonV1.version_id == self.version.id,
                SchedulerLessonV1.stable_key == str(key),
            )
            .order_by(SchedulerLessonV1.id)
            .limit(1)
        )


async def seed_school(db_session, prefix: str, *, modules=(240,)) -> School:
    seed = await seed_v1_assignment(
        db_session,
        clerk_user_id=f"{prefix}_admin",
        clerk_org_id=f"{prefix}_org",
        module_minutes=modules[0],
    )
    seed.year.preferred_end_date = date(2027, 6, 30)
    db_session.add_all(
        models.Timeslot(
            organization_id=seed.organization.id,
            day_of_week=day,
            start_time=time(hour),
            end_time=time(hour + 1),
        )
        for day in range(5)
        for hour in HOURS
    )
    school = School(db_session, seed, f"{prefix}_admin")
    school.version = await add_version(db_session, seed, status="ACTIVE", approved_at=NOW)
    school.modules[seed.assignment.id] = [(seed.module.id, modules[0])]
    link_id = await db_session.scalar(
        select(models.ClassSubjectLink.id).where(
            models.ClassSubjectLink.class_id == seed.class_.id,
            models.ClassSubjectLink.subject_id == seed.subject.id,
        )
    )
    for minutes in modules[1:]:
        await school.module(seed.assignment, link_id, minutes)
    await db_session.flush()
    return school


async def second_class(school: School, *, minutes: int):
    """Class B with the subject and teacher of class A."""
    class_, assignment, link = await add_class_sharing_subject(
        school.db, school.seed, name="B", module_minutes=minutes
    )
    school.modules[assignment.id] = [(school.seed.module.id, minutes)]
    return class_, assignment, link


def shown(lesson: SchedulerLessonV1, **extra) -> dict:
    """The lesson as the screen shows it."""
    return {
        "lesson_id": lesson.id,
        "shown_starts_at": lesson.starts_at.isoformat(),
        "shown_room_id": lesson.room_id,
        **extra,
    }


def slot(day: date, hour: int, room_id: int) -> dict:
    return {
        "date": day.isoformat(),
        "start_time": f"{hour:02}:00",
        "end_time": f"{hour + 1:02}:00",
        "room_id": room_id,
    }


def after(days: int) -> date:
    return MONDAY + timedelta(days=days)
