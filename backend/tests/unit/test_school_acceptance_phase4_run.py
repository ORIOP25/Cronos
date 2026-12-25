from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from scripts.school_acceptance import PHASE_RUNNERS, parse_args, run_phase_4
from scripts.school_acceptance_phase3 import Phase3Hooks, _blank_mark_records
from scripts.school_acceptance_phase4 import RuleFact
from scripts.school_acceptance_phase4_run import (
    _bodies_for,
    _rule_violations,
    class_name_matches,
    lessons_from_records,
    load_phase4_choices,
    parse_phase4_choices,
    post_rule_facts,
    split_groups,
)


def test_phase3_hooks_default_to_none_and_blank_records_stay_unchanged():
    hooks = Phase3Hooks()
    assert (hooks.after_setup, hooks.after_version, hooks.skip_blank_mark) == (
        None,
        None,
        None,
    )
    records = [
        {"lesson_id": 1, "teacher_id": 7, "school_date": date(2026, 3, 2)},
        {"lesson_id": 2, "teacher_id": 8, "school_date": date(2026, 3, 3)},
    ]
    assert _blank_mark_records(records, None) == records
    skipped = _blank_mark_records(records, lambda record: record["teacher_id"] == 7)
    assert skipped == [records[1]]


def _choices_data(**overrides):
    data = {
        "shift_days": 2,
        "lunch_turns": {"ALA": [[750, 810]]},
        "lunch_window": [750, 870],
        "lunch_minutes": 60,
        "concentrated_subjects": ["Matemática"],
        "max_day_minutes": 360,
        "max_week_minutes": 1800,
        "computer_subjects": ["TIC"],
        "group_subject": "PLNM",
        "subject_together": 3,
        "class_hours": {
            "class_max_day_minutes": 420,
            "class_max_week_minutes": 2100,
            "lunch_turns": [
                {
                    "building": "ALA",
                    "turns": [{"start_time": "12:30", "end_time": "13:30"}],
                }
            ],
        },
        "shift_before": "2026-01-01",
    }
    data.update(overrides)
    return data


def test_parse_phase4_choices_reads_school_and_phase_keys():
    choices = parse_phase4_choices(_choices_data())
    assert choices.school.shift_days == 2
    assert choices.school.max_day_minutes == 360
    assert choices.school.concentrated_subjects == ("Matemática",)
    assert choices.computer_subjects == ("TIC",)
    assert choices.group_subject == "PLNM"
    assert choices.subject_together == 3
    assert choices.shift_before == date(2026, 1, 1)
    assert choices.class_hours["lunch_turns"][0]["building"] == "ALA"

    null_level = parse_phase4_choices(_choices_data(subject_together=None))
    assert null_level.subject_together is None
    five = parse_phase4_choices(_choices_data(subject_together=5))
    assert five.subject_together == 5


def test_parse_phase4_choices_rejects_bad_input_and_missing_file(tmp_path: Path):
    with pytest.raises(ValueError, match="subject_together"):
        parse_phase4_choices(_choices_data(subject_together=6))
    with pytest.raises(ValueError, match="group_subject"):
        parse_phase4_choices(_choices_data(group_subject=None))
    with pytest.raises(ValueError, match="Unknown phase 4 choice"):
        parse_phase4_choices(_choices_data(extra_key=True))
    with pytest.raises(ValueError, match="class_hours"):
        parse_phase4_choices(_choices_data(class_hours="not a body"))
    with pytest.raises(ValueError, match="shift_before"):
        parse_phase4_choices(_choices_data(shift_before="31/12/2025"))
    with pytest.raises(ValueError, match="not found"):
        load_phase4_choices(tmp_path / "missing.json")


def test_split_groups_keeps_same_teacher_linked_classes_apart_and_joins_others():
    rows = [
        {"Turma": "T1", "Docente PLNM": "P0", "N.º alunos": 4, "PORT conjunto?": "Sim"},
        {"Turma": "T2", "Docente PLNM": "P0", "N.º alunos": 5, "PORT conjunto?": "Sim"},
        {"Turma": "T3", "Docente PLNM": "P0", "N.º alunos": 3, "PORT conjunto?": "Não"},
    ]
    plans = split_groups(rows, {"T1": 11, "T2": 11, "T3": 11})
    assert [tuple(cls.name for cls in plan.classes) for plan in plans] == [
        ("T1", "T3"),
        ("T2",),
    ]
    assert plans[0].teacher_process == "P0"
    assert [cls.linked for cls in plans[0].classes] == [True, False]

    together = split_groups(rows[:2], {"T1": 11, "T2": 12})
    assert len(together) == 1
    assert tuple(cls.name for cls in together[0].classes) == ("T1", "T2")

    matches_prefixed = split_groups(
        [rows[0], {**rows[1], "Turma": "T1"}],
        {"T1 - Curso": 11},
    )
    assert [tuple(cls.name for cls in plan.classes) for plan in matches_prefixed] == [
        ("T1",),
        ("T1",),
    ]


def test_class_name_matches_by_name_or_by_prefix_before_dash():
    assert class_name_matches("10A", "10A")
    assert class_name_matches("10A", "10A - GPSI")
    assert class_name_matches("10A - GPSI", "10A")
    assert not class_name_matches("10A", "10AB")
    assert not class_name_matches("10A", "11A")


def test_lessons_from_records_merges_joint_sisters_into_one_lesson():
    records = [
        {
            "lesson_id": 1,
            "assignment_id": 10,
            "class_id": 100,
            "teacher_id": 7,
            "room_id": 5,
            "school_date": date(2026, 3, 2),
            "start_minute": 510,
            "end_minute": 560,
            "building_id": 3,
            "stable_key": "L1",
        },
        {
            "lesson_id": 2,
            "assignment_id": 11,
            "class_id": 101,
            "teacher_id": 7,
            "room_id": 5,
            "school_date": date(2026, 3, 2),
            "start_minute": 510,
            "end_minute": 560,
            "building_id": 3,
            "stable_key": "L1",
        },
    ]
    lessons = lessons_from_records(
        records,
        teachers={7: "P7"},
        classes={100: "10A", 101: "10B"},
        subjects={10: "Matemática", 11: "Matemática"},
        rooms={5: "Sala 1"},
        buildings={3: "ALA"},
        modules={1: frozenset({"M1"}), 2: frozenset({"M1"})},
    )
    assert len(lessons) == 1
    lesson = lessons[0]
    assert lesson.key == "L1"
    assert lesson.classes == ("10A", "10B")
    assert (lesson.teacher, lesson.subject, lesson.room, lesson.building) == (
        "P7",
        "Matemática",
        "Sala 1",
        "ALA",
    )
    assert (lesson.day, lesson.start, lesson.end) == (date(2026, 3, 2), 510, 560)
    assert lesson.modules == frozenset({"M1"})


class _FakeResponse:
    def __init__(self, status_code: int, payload: dict | None = None):
        self.status_code = status_code
        self._payload = payload
        self.text = "" if payload is not None else "sem corpo"

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class _FakeClient:
    def __init__(self, responses: list[_FakeResponse]):
        self.responses = list(responses)
        self.calls: list[tuple[str, dict]] = []

    async def post(self, url: str, json: dict):
        self.calls.append((url, json))
        return self.responses.pop(0)


@pytest.mark.asyncio
async def test_post_rule_facts_records_refusals_with_bodies_and_continues():
    facts = [
        RuleFact(id="R1", kind="unavailable", active=True, teachers=("P1",)),
        RuleFact(id="R2", kind="unavailable", active=True, teachers=("P2",)),
        RuleFact(id="R3", kind="unavailable", active=True, teachers=("P1",)),
    ]
    responses = [
        _FakeResponse(200, {"sentence": "ok"}),
        _FakeResponse(201, {"id": 1}),
        _FakeResponse(422, {"detail": {"code": "RULE_INVALID", "message": "Regra impossível"}}),
        _FakeResponse(200, {"sentence": "ok"}),
        _FakeResponse(201, {"id": 3}),
    ]
    client = _FakeClient(responses)

    def find(kind: str, name: str) -> int:
        if kind != "teacher":
            raise LookupError(f"{kind} {name!r} not found")
        return {"P1": 1, "P2": 2}[name]

    result = await post_rule_facts(client, "/api/v1", facts, find)

    assert result["created"] == 2
    assert result["created_ids"] == ["R1", "R3"]
    [refused] = result["refused"]
    assert refused["rule_id"] == "R2"
    assert "Regra impossível" in refused["reason"]
    assert refused["bodies"] == [client.calls[2][1]]
    assert [url for url, _ in client.calls] == [
        "/api/v1/school-rules/preview",
        "/api/v1/school-rules",
        "/api/v1/school-rules/preview",
        "/api/v1/school-rules/preview",
        "/api/v1/school-rules",
    ]


@pytest.mark.asyncio
async def test_post_rule_facts_records_lookup_error_and_continues():
    facts = [
        RuleFact(id="R1", kind="unavailable", active=True, teachers=("MISSING",)),
        RuleFact(id="R2", kind="unavailable", active=True, teachers=("P1",)),
    ]
    client = _FakeClient([_FakeResponse(200, {"sentence": "ok"}), _FakeResponse(201, {"id": 2})])

    def find(kind: str, name: str) -> int:
        if name != "P1":
            raise LookupError(f"teacher {name!r} not found")
        return 1

    result = await post_rule_facts(client, "/api/v1", facts, find)
    assert result["created"] == 1
    assert result["refused"][0]["rule_id"] == "R1"
    assert "MISSING" in result["refused"][0]["reason"]
    assert result["refused"][0]["bodies"] == []


def test_fixed_outside_fact_also_sends_subject_window():
    fact = RuleFact(
        id="S1",
        kind="fixed",
        active=True,
        weekdays=(0,),
        start_min=510,
        end_min=620,
        classes=("10A",),
        subjects=("Desporto",),
        building="ALA",
        values={"outside": True, "asked": 2},
    )
    bodies = _bodies_for(
        fact, lambda kind, name: {"class": 10, "subject": 20, "building": 50}[kind]
    )
    assert [body["kind"] for body in bodies] == ["FIXED_LESSON", "SUBJECT_WINDOW"]
    window = bodies[1]
    assert (window["weekdays"], window["start_time"], window["end_time"]) == (
        [0],
        "08:30:00",
        "10:20:00",
    )
    assert {target["kind"] for target in window["targets"]} == {
        "class",
        "subject",
        "building",
    }


def test_rule_violations_counts_every_result_for_the_same_rule_id():
    results = {
        "R1": [{"violations": 2}, {"violations": 3}],
        "COMPUTERS": [{"violations": 1}],
        "R2": [{"violations": 0}],
    }
    assert _rule_violations(results) == 6


def test_phase_runners_has_four_and_phase_four_requires_choices(tmp_path: Path):
    assert PHASE_RUNNERS[4] is run_phase_4
    with pytest.raises(SystemExit):
        parse_args(["--handover-dir", str(tmp_path), "--phase", "4"])
    choices = tmp_path / "phase4.json"
    args = parse_args(
        ["--handover-dir", str(tmp_path), "--phase", "4", "--phase4-choices", str(choices)]
    )
    assert args.phase == 4
    assert args.phase4_choices == choices
