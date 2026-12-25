"""Contract for migration 0017_availability_marks (W03, W04, W07, W08, W26).

Each test returns the schema to ``head`` in a ``finally`` block so a failure
never leaves the shared test database on an intermediate revision.
"""

import asyncio
from datetime import date, time, timedelta
from itertools import count

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from alembic import command
from app.scheduler.domain.calendar import normalize_period
from app.scheduler.infrastructure.snapshot import _load_unavailability
from scripts import audit_database_integrity
from tests._support.db_fixtures import TestingSessionLocal, _alembic_config, sync_test_engine
from tests.unit.test_scheduler_snapshot_preferences_v1 import _calendar

pytestmark = pytest.mark.postgresql

PREVIOUS_REVISION = "0016_partial_and_deadline_auth"
IMPOSSIBLE, AVOID, NEUTRAL, PREFERRED = -1, 0, 1, 2
AULAS, ADICIONAIS, CARGOS = 2, 0, 3
_markers = count(1)


class _School:
    """Raw-SQL fixture: one organization with a 10-timeslot ACTIVE grid."""

    def __init__(self, connection):
        self.connection = connection
        marker = f"marks{next(_markers)}"
        self.organization_id = self._scalar(
            "INSERT INTO public.organization(name, clerk_org_id, plan_status) "
            "VALUES (:n, :c, 'active') RETURNING id",
            n=f"Org {marker}",
            c=f"org-{marker}",
        )
        self.marker = marker
        self.course_id = self._scalar(
            "INSERT INTO public.course(name, abbreviation, organization_id, is_archived) "
            "VALUES ('Course', :a, :o, false) RETURNING id",
            a=marker.upper()[:10],
            o=self.organization_id,
        )
        self.active_slots = self.add_grid("ACTIVE", "2026-09-01")
        self.slots = self.active_slots

    def _scalar(self, sql, **params):
        return self.connection.execute(text(sql), params).scalar_one()

    def add_grid(self, state, effective_date):
        grid_id = self._scalar(
            "INSERT INTO public.grid_version(organization_id, effective_date, state) "
            "VALUES (:o, :d, CAST(:s AS public.gridversionstate)) RETURNING id",
            o=self.organization_id,
            d=effective_date,
            s=state,
        )
        slot_ids = []
        for day in range(5):
            for hour in (8, 9):
                slot_ids.append(
                    self._scalar(
                        "INSERT INTO public.timeslot(organization_id, grid_version_id, "
                        "day_of_week, start_time, end_time) "
                        "VALUES (:o, :g, :d, :s, :e) RETURNING id",
                        o=self.organization_id,
                        g=grid_id,
                        d=day,
                        s=time(hour, 0),
                        e=time(hour, 50),
                    )
                )
        return slot_ids

    def add_teacher(self, name):
        account_id = self._scalar(
            'INSERT INTO public."user"(email, name, created_at, updated_at) '
            "VALUES (:e, :n, now(), now()) RETURNING id",
            e=f"{name}.{self.marker}@example.test",
            n=name,
        )
        membership_id = self._scalar(
            "INSERT INTO public.organization_membership("
            "organization_id, account_id, organization_display_name, lifecycle_status, "
            "access_status, teacher_access_mode, can_admin, can_teach, lock_version, "
            "created_at, updated_at) VALUES (:o, :a, :n, 'active', 'active', "
            "'platform', false, true, 0, now(), now()) RETURNING id",
            o=self.organization_id,
            a=account_id,
            n=name,
        )
        return self._scalar(
            "INSERT INTO public.teacher(organization_id, organization_membership_id) "
            "VALUES (:o, :m) RETURNING id",
            o=self.organization_id,
            m=membership_id,
        )

    def add_class(self, name):
        return self._scalar(
            "INSERT INTO public.class(name, size, start_year, end_year, grade_level, "
            "is_archived, course_id, organization_id) "
            "VALUES (:n, 20, 2026, 2029, 10, false, :c, :o) RETURNING id",
            n=name,
            c=self.course_id,
            o=self.organization_id,
        )

    def teacher_rows(self, teacher_id, scores, slots=None):
        """Write old-style rows: ``scores`` maps slot index to score."""
        slots = slots or self.slots
        for index, score in scores.items():
            self.connection.execute(
                text(
                    "INSERT INTO public.availability(organization_id, teacher_id, "
                    "timeslot_id, score) VALUES (:o, :t, :s, :v)"
                ),
                {"o": self.organization_id, "t": teacher_id, "s": slots[index], "v": score},
            )

    def class_rows(self, class_id, scores, slots=None):
        slots = slots or self.slots
        for index, score in scores.items():
            self.connection.execute(
                text(
                    "INSERT INTO public.class_availability(organization_id, class_id, "
                    "timeslot_id, score) VALUES (:o, :c, :s, :v)"
                ),
                {"o": self.organization_id, "c": class_id, "s": slots[index], "v": score},
            )

    def preferred_constraint(self, teacher_id, slot_index):
        self.connection.execute(
            text(
                'INSERT INTO public."constraint"(organization_id, rule_type, teacher_id, '
                "timeslot_id) VALUES (:o, 'teacher_preferred', :t, :s)"
            ),
            {"o": self.organization_id, "t": teacher_id, "s": self.slots[slot_index]},
        )


def _teacher_marks(connection, teacher_id, slots):
    """Return ``(submitted, {slot index: score})`` after the upgrade."""
    submitted = connection.execute(
        text("SELECT availability_submitted FROM public.teacher WHERE id = :t"),
        {"t": teacher_id},
    ).scalar_one()
    rows = dict(
        connection.execute(
            text("SELECT timeslot_id, score FROM public.availability WHERE teacher_id = :t"),
            {"t": teacher_id},
        ).all()
    )
    return submitted, {index: rows[slot] for index, slot in enumerate(slots) if slot in rows}


def _class_marks(connection, class_id, slots):
    submitted = connection.execute(
        text('SELECT availability_submitted FROM public."class" WHERE id = :c'),
        {"c": class_id},
    ).scalar_one()
    rows = dict(
        connection.execute(
            text("SELECT timeslot_id, score FROM public.class_availability WHERE class_id = :c"),
            {"c": class_id},
        ).all()
    )
    return submitted, {index: rows[slot] for index, slot in enumerate(slots) if slot in rows}


def _upgrade_from_previous(seed):
    """Seed old-style data at 0016, then upgrade to head."""
    config = _alembic_config()
    command.downgrade(config, PREVIOUS_REVISION)
    with sync_test_engine.begin() as connection:
        seeded = seed(connection)
    command.upgrade(config, "head")
    return seeded


def test_models_match_the_migrated_schema(clean_database):
    config = _alembic_config()
    command.upgrade(config, "head")
    command.check(config)


def test_f3_r07_teacher_with_preferencial_converts_to_marks(clean_database):
    def seed(connection):
        school = _School(connection)
        teacher_id = school.add_teacher("rule")
        # 2 Preferencial, 3 explicit Neutro, 1 Evitar, 2 Impossivel, 2 cells without a row.
        school.teacher_rows(
            teacher_id,
            {
                0: PREFERRED,
                1: PREFERRED,
                2: NEUTRAL,
                3: NEUTRAL,
                4: NEUTRAL,
                5: AVOID,
                6: IMPOSSIBLE,
                7: IMPOSSIBLE,
            },
        )
        return school, teacher_id

    try:
        school, teacher_id = _upgrade_from_previous(seed)
        with sync_test_engine.connect() as connection:
            submitted, marks = _teacher_marks(connection, teacher_id, school.slots)
    finally:
        command.upgrade(_alembic_config(), "head")
    assert submitted is True
    assert sorted(marks.values()) == [ADICIONAIS] * 6 + [AULAS] * 2
    assert marks[0] == marks[1] == AULAS
    assert 6 not in marks and 7 not in marks  # Impossivel is blank: no row
    assert marks[8] == marks[9] == ADICIONAIS  # missing cells counted as Neutro


def test_f3_r08_teacher_without_preferencial_neutro_becomes_aulas(clean_database):
    def seed(connection):
        school = _School(connection)
        teacher_id = school.add_teacher("plain")
        school.teacher_rows(teacher_id, {0: NEUTRAL, 1: AVOID, 2: IMPOSSIBLE})
        return school, teacher_id

    try:
        school, teacher_id = _upgrade_from_previous(seed)
        with sync_test_engine.connect() as connection:
            submitted, marks = _teacher_marks(connection, teacher_id, school.slots)
    finally:
        command.upgrade(_alembic_config(), "head")
    assert submitted is True
    assert marks[0] == AULAS
    assert marks[1] == ADICIONAIS
    assert 2 not in marks
    # The seven cells without a row counted as Neutro, so they are Aulas.
    assert [marks[i] for i in range(3, 10)] == [AULAS] * 7


def test_f3_r25_teacher_impossible_everywhere_is_submitted_with_no_rows(clean_database):
    def seed(connection):
        school = _School(connection)
        teacher_id = school.add_teacher("blocked")
        school.teacher_rows(teacher_id, dict.fromkeys(range(10), IMPOSSIBLE))
        return school, teacher_id

    try:
        school, teacher_id = _upgrade_from_previous(seed)
        with sync_test_engine.connect() as connection:
            submitted, marks = _teacher_marks(connection, teacher_id, school.slots)
    finally:
        command.upgrade(_alembic_config(), "head")
    assert submitted is True
    assert marks == {}


def test_teacher_without_rows_stays_without_proposal(clean_database):
    def seed(connection):
        school = _School(connection)
        return school, school.add_teacher("none")

    try:
        school, teacher_id = _upgrade_from_previous(seed)
        with sync_test_engine.connect() as connection:
            submitted, marks = _teacher_marks(connection, teacher_id, school.slots)
    finally:
        command.upgrade(_alembic_config(), "head")
    assert submitted is False
    assert marks == {}


def test_f3_r33_preferred_constraint_counts_as_preferencial(clean_database):
    def seed(connection):
        school = _School(connection)
        teacher_id = school.add_teacher("constraint")
        # No 2-row, but a teacher_preferred constraint on slot 3; Neutro on slot 3 and 4.
        school.teacher_rows(teacher_id, {3: NEUTRAL, 4: NEUTRAL, 5: AVOID, 6: IMPOSSIBLE})
        school.preferred_constraint(teacher_id, 3)
        return school, teacher_id

    try:
        school, teacher_id = _upgrade_from_previous(seed)
        with sync_test_engine.connect() as connection:
            submitted, marks = _teacher_marks(connection, teacher_id, school.slots)
    finally:
        command.upgrade(_alembic_config(), "head")
    assert submitted is True
    assert marks[3] == AULAS  # Neutro on the constraint's timeslot
    assert marks[4] == ADICIONAIS  # other Neutro: the teacher has a Preferencial
    assert marks[5] == ADICIONAIS
    assert 6 not in marks
    assert marks[0] == marks[9] == ADICIONAIS


def test_class_marks_convert_with_the_same_rule(clean_database):
    def seed(connection):
        school = _School(connection)
        with_preferred = school.add_class("10A")
        without_preferred = school.add_class("10B")
        empty = school.add_class("10C")
        school.class_rows(with_preferred, {0: PREFERRED, 1: AVOID, 2: IMPOSSIBLE})
        school.class_rows(without_preferred, {0: AVOID, 1: IMPOSSIBLE})
        return school, with_preferred, without_preferred, empty

    try:
        school, with_preferred, without_preferred, empty = _upgrade_from_previous(seed)
        with sync_test_engine.connect() as connection:
            first = _class_marks(connection, with_preferred, school.slots)
            second = _class_marks(connection, without_preferred, school.slots)
            third = _class_marks(connection, empty, school.slots)
    finally:
        command.upgrade(_alembic_config(), "head")
    submitted, marks = first
    assert submitted is True
    assert marks[0] == AULAS
    assert marks[1] == ADICIONAIS
    assert 2 not in marks
    assert [marks[i] for i in range(3, 10)] == [ADICIONAIS] * 7
    submitted, marks = second
    assert submitted is True
    assert marks[0] == ADICIONAIS
    assert 1 not in marks
    assert [marks[i] for i in range(2, 10)] == [AULAS] * 8
    assert third == (False, {})


def test_timeslots_of_grids_that_are_not_active_or_pending_are_not_converted(clean_database):
    def seed(connection):
        school = _School(connection)
        rejected_slots = school.add_grid("REJECTED", "2025-09-01")
        pending_slots = school.add_grid("PENDING", "2027-09-01")
        teacher_id = school.add_teacher("grids")
        school.teacher_rows(teacher_id, {0: PREFERRED})
        school.teacher_rows(teacher_id, {0: AVOID, 1: PREFERRED}, rejected_slots)
        school.teacher_rows(teacher_id, {0: NEUTRAL}, pending_slots)
        return school, teacher_id, rejected_slots, pending_slots

    try:
        school, teacher_id, rejected_slots, pending_slots = _upgrade_from_previous(seed)
        with sync_test_engine.connect() as connection:
            _, rejected = _teacher_marks(connection, teacher_id, rejected_slots)
            _, pending = _teacher_marks(connection, teacher_id, pending_slots)
    finally:
        command.upgrade(_alembic_config(), "head")
    assert rejected == {0: AVOID, 1: PREFERRED}  # untouched
    assert pending[0] == ADICIONAIS  # converted: this teacher has a Preferencial
    assert len(pending) == 10


def _convert_teacher(seed):
    """Upgrade seeded data and return ``(school, submitted, marks)`` of the teacher."""
    try:
        school, teacher_id, slots = _upgrade_from_previous(seed)
        with sync_test_engine.connect() as connection:
            submitted, marks = _teacher_marks(connection, teacher_id, slots)
    finally:
        command.upgrade(_alembic_config(), "head")
    return school, submitted, marks


def test_teacher_with_only_neutro_rows_is_not_submitted_and_loses_the_rows(clean_database):
    def seed(connection):
        school = _School(connection)
        teacher_id = school.add_teacher("neutro")
        school.teacher_rows(teacher_id, dict.fromkeys(range(10), NEUTRAL))
        return school, teacher_id, school.slots

    _, submitted, marks = _convert_teacher(seed)
    assert submitted is False
    assert marks == {}


def test_teacher_with_rows_only_on_the_pending_grid_is_converted(clean_database):
    def seed(connection):
        school = _School(connection)
        pending = school.add_grid("PENDING", "2027-09-01")
        teacher_id = school.add_teacher("pending")
        school.teacher_rows(teacher_id, {0: AVOID, 1: NEUTRAL}, pending)
        return school, teacher_id, pending

    _, submitted, marks = _convert_teacher(seed)
    assert submitted is True
    assert marks[0] == ADICIONAIS
    assert [marks[i] for i in range(1, 10)] == [AULAS] * 9


def test_teacher_preferred_only_on_a_dead_grid_is_submitted_with_adicionais(clean_database):
    def seed(connection):
        school = _School(connection)
        dead = school.add_grid("REJECTED", "2025-09-01")
        teacher_id = school.add_teacher("dead")
        school.teacher_rows(teacher_id, {1: PREFERRED}, dead)
        school.teacher_rows(teacher_id, dict.fromkeys(range(10), NEUTRAL))
        return school, teacher_id, school.slots

    _, submitted, marks = _convert_teacher(seed)
    assert submitted is True
    assert marks == dict.fromkeys(range(10), ADICIONAIS)


def test_avoid_and_impossible_on_preferred_constraint_slots(clean_database):
    def seed(connection):
        school = _School(connection)
        teacher_id = school.add_teacher("slots")
        school.teacher_rows(teacher_id, {3: AVOID, 4: IMPOSSIBLE, 5: NEUTRAL})
        school.preferred_constraint(teacher_id, 3)
        school.preferred_constraint(teacher_id, 4)
        return school, teacher_id, school.slots

    _, submitted, marks = _convert_teacher(seed)
    assert submitted is True
    assert marks[3] == ADICIONAIS
    assert 4 not in marks
    assert marks[5] == ADICIONAIS


def test_constraint_only_teacher_with_neutro_rows_is_submitted(clean_database):
    def seed(connection):
        school = _School(connection)
        teacher_id = school.add_teacher("constraintonly")
        school.teacher_rows(teacher_id, dict.fromkeys(range(10), NEUTRAL))
        school.preferred_constraint(teacher_id, 2)
        return school, teacher_id, school.slots

    _, submitted, marks = _convert_teacher(seed)
    assert submitted is True
    assert marks[2] == AULAS
    assert [marks[i] for i in range(10) if i != 2] == [ADICIONAIS] * 9


def test_class_on_the_pending_grid_is_converted_and_empty_class_is_not_submitted(clean_database):
    def seed(connection):
        school = _School(connection)
        pending = school.add_grid("PENDING", "2027-09-01")
        class_id = school.add_class("10P")
        empty_class = school.add_class("10E")
        school.class_rows(class_id, {0: AVOID}, pending)
        return school, class_id, empty_class, pending

    try:
        school, class_id, empty_class, pending = _upgrade_from_previous(seed)
        with sync_test_engine.connect() as connection:
            submitted, marks = _class_marks(connection, class_id, pending)
            empty = _class_marks(connection, empty_class, pending)
    finally:
        command.upgrade(_alembic_config(), "head")
    assert submitted is True
    assert marks[0] == ADICIONAIS
    assert [marks[i] for i in range(1, 10)] == [AULAS] * 9
    assert empty == (False, {})


def test_new_schema_enforces_marks_and_tenant_contract(clean_database):
    config = _alembic_config()
    command.upgrade(config, "head")
    with sync_test_engine.begin() as connection:
        school = _School(connection)
        teacher_id = school.add_teacher("schema")
        class_id = school.add_class("10S")
        school.teacher_rows(teacher_id, {0: AULAS})
        connection.execute(
            text(
                "INSERT INTO public.availability(organization_id, teacher_id, timeslot_id, "
                "score, week) VALUES (:o, :t, :s, 3, 2)"
            ),
            {"o": school.organization_id, "t": teacher_id, "s": school.slots[0]},
        )
        connection.execute(
            text(
                "INSERT INTO public.teacher_lunch_preference(organization_id, teacher_id, "
                "weekday, week, start_time) VALUES (:o, :t, 0, 1, '12:00')"
            ),
            {"o": school.organization_id, "t": teacher_id},
        )
    for sql, params in (
        (
            "INSERT INTO public.availability(organization_id, teacher_id, timeslot_id, score) "
            "VALUES (:o, :t, :s, 1)",
            {},
        ),
        (
            "INSERT INTO public.availability(organization_id, teacher_id, timeslot_id, "
            "score, week) VALUES (:o, :t, :s, 0, 3)",
            {},
        ),
        (  # week 1 of the same timeslot already exists
            "INSERT INTO public.availability(organization_id, teacher_id, timeslot_id, score) "
            "VALUES (:o, :t, :s, 0)",
            {},
        ),
        (
            "INSERT INTO public.class_availability(organization_id, class_id, timeslot_id, "
            "score) VALUES (:o, :c, :s, 3)",
            {},
        ),
        (
            "INSERT INTO public.teacher_lunch_preference(organization_id, teacher_id, "
            "weekday, week, start_time) VALUES (:o, :t, 0, 1, '13:00')",
            {},
        ),
    ):
        with pytest.raises(IntegrityError), sync_test_engine.begin() as connection:
            connection.execute(
                text(sql),
                {
                    "o": school.organization_id,
                    "t": teacher_id,
                    "c": class_id,
                    "s": school.slots[0],
                    **params,
                },
            )
    with sync_test_engine.connect() as connection:
        flags = connection.execute(
            text(
                "SELECT relrowsecurity, relforcerowsecurity FROM pg_class "
                "WHERE relnamespace = 'public'::regnamespace "
                "AND relname = 'teacher_lunch_preference'"
            )
        ).one()
        assert tuple(flags) == (True, True)
        policies = connection.execute(
            text(
                "SELECT policyname FROM pg_policies "
                "WHERE schemaname = 'public' AND tablename = 'teacher_lunch_preference'"
            )
        ).scalars()
        assert list(policies) == ["tenant_isolation"]
        privileges = connection.execute(
            text(
                "SELECT privilege_type FROM information_schema.role_table_grants "
                "WHERE table_schema = 'public' AND table_name = 'teacher_lunch_preference' "
                "AND grantee = 'cronos_app'"
            )
        ).scalars()
        assert set(privileges) == {"SELECT", "INSERT", "UPDATE", "DELETE"}
        foreign_keys = {
            tuple(fk["constrained_columns"])
            for fk in inspect(connection).get_foreign_keys(
                "teacher_lunch_preference", schema="public"
            )
        }
        assert ("organization_id", "teacher_id") in foreign_keys
        assert audit_database_integrity._audit_connection(connection) == []


def test_downgrade_restores_the_four_level_schema(clean_database):
    config = _alembic_config()
    command.upgrade(config, "head")
    with sync_test_engine.begin() as connection:
        school = _School(connection)
        teacher_id = school.add_teacher("down")
        class_id = school.add_class("10D")
        empty_teacher = school.add_teacher("downempty")
        connection.execute(
            text("UPDATE public.teacher SET availability_submitted = true WHERE id = :t"),
            {"t": teacher_id},
        )
        connection.execute(
            text('UPDATE public."class" SET availability_submitted = true WHERE id = :c'),
            {"c": class_id},
        )
        school.teacher_rows(teacher_id, {0: AULAS, 1: CARGOS, 2: ADICIONAIS})
        school.class_rows(class_id, {0: AULAS})
        connection.execute(
            text(
                "INSERT INTO public.availability(organization_id, teacher_id, timeslot_id, "
                "score, week) VALUES (:o, :t, :s, 2, 2)"
            ),
            {"o": school.organization_id, "t": teacher_id, "s": school.slots[5]},
        )
        connection.execute(
            text(
                "INSERT INTO public.teacher_lunch_preference(organization_id, teacher_id, "
                "weekday, week, start_time) VALUES (:o, :t, 0, 1, '12:00')"
            ),
            {"o": school.organization_id, "t": teacher_id},
        )
    try:
        command.downgrade(config, PREVIOUS_REVISION)
        with sync_test_engine.connect() as connection:
            rows = dict(
                connection.execute(
                    text(
                        "SELECT timeslot_id, score FROM public.availability WHERE teacher_id = :t"
                    ),
                    {"t": teacher_id},
                ).all()
            )
            class_rows = dict(
                connection.execute(
                    text(
                        "SELECT timeslot_id, score FROM public.class_availability "
                        "WHERE class_id = :c"
                    ),
                    {"c": class_id},
                ).all()
            )
            empty_rows = connection.execute(
                text("SELECT count(*) FROM public.availability WHERE teacher_id = :t"),
                {"t": empty_teacher},
            ).scalar_one()
            tables = inspect(connection).get_table_names(schema="public")
            columns = {c["name"] for c in inspect(connection).get_columns("availability")}
            uniques = [
                tuple(u["column_names"])
                for u in inspect(connection).get_unique_constraints("availability")
            ]
    finally:
        command.upgrade(config, "head")
    slots = school.slots
    assert "teacher_lunch_preference" not in tables
    assert "week" not in columns
    assert ("organization_id", "teacher_id", "timeslot_id") in uniques
    assert rows[slots[0]] == PREFERRED  # Aulas
    assert rows[slots[1]] == AVOID  # Cargos (3) becomes 0
    assert rows[slots[2]] == AVOID  # Adicionais
    assert slots[5] in rows and rows[slots[5]] == IMPOSSIBLE  # week-2 row gone; blank is -1
    assert all(rows[slots[i]] == IMPOSSIBLE for i in range(3, 10))
    assert len(rows) == 10
    assert class_rows[slots[0]] == PREFERRED
    assert all(class_rows[slots[i]] == IMPOSSIBLE for i in range(1, 10))
    assert empty_rows == 0  # a resource without a proposal gets no rows


# --- S2: the engine reads converted marks like the four levels before (F3-R33, F3-R19) ---


EXPECTED_HARD = {
    ("class", 1, date(2026, 9, 8), time(8, 0)),
    ("class", 1, date(2026, 9, 15), time(8, 0)),
    ("class", 2, date(2026, 9, 7), time(9, 0)),
    ("class", 2, date(2026, 9, 14), time(9, 0)),
    ("teacher", 1, date(2026, 9, 8), time(9, 0)),
    ("teacher", 1, date(2026, 9, 15), time(9, 0)),
    ("teacher", 2, date(2026, 9, 8), time(8, 0)),
    ("teacher", 2, date(2026, 9, 15), time(8, 0)),
}
EXPECTED_SOFT_ONLY = {
    ("class", 1, date(2026, 9, 7), time(9, 0)),
    ("class", 1, date(2026, 9, 8), time(9, 0)),
    ("class", 1, date(2026, 9, 9), time(8, 0)),
    ("class", 1, date(2026, 9, 9), time(9, 0)),
    ("class", 1, date(2026, 9, 10), time(8, 0)),
    ("class", 1, date(2026, 9, 10), time(9, 0)),
    ("class", 1, date(2026, 9, 11), time(8, 0)),
    ("class", 1, date(2026, 9, 11), time(9, 0)),
    ("class", 1, date(2026, 9, 14), time(9, 0)),
    ("class", 1, date(2026, 9, 15), time(9, 0)),
    ("class", 1, date(2026, 9, 16), time(8, 0)),
    ("class", 1, date(2026, 9, 16), time(9, 0)),
    ("class", 1, date(2026, 9, 17), time(8, 0)),
    ("class", 1, date(2026, 9, 17), time(9, 0)),
    ("class", 1, date(2026, 9, 18), time(8, 0)),
    ("class", 1, date(2026, 9, 18), time(9, 0)),
    ("class", 2, date(2026, 9, 7), time(8, 0)),
    ("class", 2, date(2026, 9, 14), time(8, 0)),
    ("teacher", 1, date(2026, 9, 7), time(9, 0)),
    ("teacher", 1, date(2026, 9, 8), time(8, 0)),
    ("teacher", 1, date(2026, 9, 9), time(8, 0)),
    ("teacher", 1, date(2026, 9, 9), time(9, 0)),
    ("teacher", 1, date(2026, 9, 10), time(8, 0)),
    ("teacher", 1, date(2026, 9, 10), time(9, 0)),
    ("teacher", 1, date(2026, 9, 11), time(8, 0)),
    ("teacher", 1, date(2026, 9, 11), time(9, 0)),
    ("teacher", 1, date(2026, 9, 14), time(9, 0)),
    ("teacher", 1, date(2026, 9, 15), time(8, 0)),
    ("teacher", 1, date(2026, 9, 16), time(8, 0)),
    ("teacher", 1, date(2026, 9, 16), time(9, 0)),
    ("teacher", 1, date(2026, 9, 17), time(8, 0)),
    ("teacher", 1, date(2026, 9, 17), time(9, 0)),
    ("teacher", 1, date(2026, 9, 18), time(8, 0)),
    ("teacher", 1, date(2026, 9, 18), time(9, 0)),
    ("teacher", 2, date(2026, 9, 7), time(9, 0)),
    ("teacher", 2, date(2026, 9, 14), time(9, 0)),
    ("teacher", 3, date(2026, 9, 7), time(8, 0)),
    ("teacher", 3, date(2026, 9, 7), time(9, 0)),
    ("teacher", 3, date(2026, 9, 8), time(8, 0)),
    ("teacher", 3, date(2026, 9, 9), time(8, 0)),
    ("teacher", 3, date(2026, 9, 9), time(9, 0)),
    ("teacher", 3, date(2026, 9, 10), time(8, 0)),
    ("teacher", 3, date(2026, 9, 10), time(9, 0)),
    ("teacher", 3, date(2026, 9, 11), time(8, 0)),
    ("teacher", 3, date(2026, 9, 11), time(9, 0)),
    ("teacher", 3, date(2026, 9, 14), time(8, 0)),
    ("teacher", 3, date(2026, 9, 14), time(9, 0)),
    ("teacher", 3, date(2026, 9, 15), time(8, 0)),
    ("teacher", 3, date(2026, 9, 16), time(8, 0)),
    ("teacher", 3, date(2026, 9, 16), time(9, 0)),
    ("teacher", 3, date(2026, 9, 17), time(8, 0)),
    ("teacher", 3, date(2026, 9, 17), time(9, 0)),
    ("teacher", 3, date(2026, 9, 18), time(8, 0)),
    ("teacher", 3, date(2026, 9, 18), time(9, 0)),
}


def _keys(rows):
    return {
        (row.resource_type.value, row.resource_id, row.period.school_date, row.period.start_local)
        for row in rows
    }


def test_f3_r33_the_engine_reads_the_converted_marks_like_the_four_levels(clean_database):
    def seed(connection):
        school = _School(connection)
        pref = school.add_teacher("pref")
        plain = school.add_teacher("plain")
        constrained = school.add_teacher("constrained")
        neutral = school.add_teacher("neutral")
        school.teacher_rows(pref, {0: PREFERRED, 1: NEUTRAL, 2: AVOID, 3: IMPOSSIBLE})
        school.teacher_rows(plain, {0: NEUTRAL, 1: AVOID, 2: IMPOSSIBLE})
        school.preferred_constraint(constrained, 3)
        school.teacher_rows(neutral, dict.fromkeys(range(10), NEUTRAL))
        class_pref = school.add_class("10A")
        class_plain = school.add_class("10B")
        school.class_rows(class_pref, {0: PREFERRED, 1: AVOID, 2: IMPOSSIBLE})
        school.class_rows(class_plain, {0: AVOID, 1: IMPOSSIBLE})
        slots = connection.execute(
            text(
                "SELECT id, day_of_week, start_time, end_time FROM public.timeslot "
                "WHERE organization_id = :o"
            ),
            {"o": school.organization_id},
        ).all()
        return school, slots, (pref, plain, constrained, neutral), (class_pref, class_plain)

    async def load_new(school, calendar, teacher_ids, class_ids):
        async with TestingSessionLocal() as session:
            return await _load_unavailability(
                session,
                school.organization_id,
                calendar=calendar,
                lunch_rule=None,
                timezone_name="Europe/Lisbon",
                teacher_ids=frozenset(teacher_ids),
                class_ids=frozenset(class_ids),
            )

    try:
        school, slots, teacher_ids, class_ids = _upgrade_from_previous(seed)
        signatures = {
            row.id: (None, row.day_of_week, row.start_time, row.end_time) for row in slots
        }
        periods = tuple(
            normalize_period(
                date(2026, 9, 7) + timedelta(days=week * 7 + day), start, end, "Europe/Lisbon"
            )
            for week in range(2)
            for _building, day, start, end in sorted(set(signatures.values()))
        )
        calendar = _calendar(periods, signatures)
        loaded = asyncio.run(load_new(school, calendar, teacher_ids, class_ids))
        new_hard, new_soft = loaded.hard, loaded.soft
        lunch_days = loaded.teacher_lunch_days
    finally:
        command.upgrade(_alembic_config(), "head")

    # The hard and soft sets expected after migration 0024, recorded from the
    # previous constraint-reading code before the legacy reader was removed.
    assert _keys(new_hard) == EXPECTED_HARD
    assert _keys(new_soft) - _keys(new_hard) == EXPECTED_SOFT_ONLY
    assert lunch_days == frozenset()
