"""Pure rules of the availability proposals workbook (S18)."""

from __future__ import annotations

import json
from datetime import date, time

import pytest

from app.scheduler.domain.availability_marks import (
    ADDITIONAL_SCORE,
    LESSONS_SCORE,
    ROLES_SCORE,
)
from app.services.availability_proposal_policy import (
    GridBlock,
    GridBuilding,
    SchoolContext,
    StoredAvailability,
    TeacherInfo,
    TeacherSelection,
    analyse_proposals,
    parse_proposal_sheet,
    selection_changes,
)

AT = "2026-09-01T10:00:00+01:00"
_UNSET = object()


def _school() -> SchoolContext:
    buildings = (
        GridBuilding(
            1,
            "E1",
            True,
            (GridBlock(101, 0), GridBlock(102, 0), GridBlock(103, 1)),
        ),
        GridBuilding(2, "P-2", True, (GridBlock(201, 0), GridBlock(202, 1))),
        GridBuilding(
            3,
            "EXT",
            False,
            (GridBlock(101, 0), GridBlock(102, 0), GridBlock(103, 1)),
        ),
    )
    teachers = {
        process: TeacherInfo(index + 10, name)
        for index, (process, name) in enumerate(
            (
                ("P1", "Ana Exemplo"),
                ("P2", "Bruno Exemplo"),
                ("P3", "Carla Exemplo"),
                ("P4", "Diogo Exemplo"),
            )
        )
    }
    return SchoolContext(teachers, buildings)


def _total_school() -> SchoolContext:
    sede = tuple(GridBlock(101 + index, index // 2) for index in range(8))
    polo = tuple(GridBlock(201 + index, index) for index in range(7))
    buildings = (
        GridBuilding(1, "E1", True, sede),
        GridBuilding(2, "P-2", True, polo),
        GridBuilding(3, "EXT", False, sede),
    )
    teachers = {"P1": TeacherInfo(11, "Ana Exemplo")}
    return SchoolContext(teachers, buildings)


SCHOOL = _school()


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
    teacher: str = "P1",
    pid: str | None = None,
    *,
    key: str | None = None,
    at: str = AT,
    status: str = "submitted",
    met: bool = True,
    mode: str = "weekly",
    cells: tuple = (),
    full_days: tuple = (),
    lunches: tuple = (),
    notes: object = _UNSET,
) -> dict:
    payload: dict = {
        "mode": mode,
        "cells": list(cells),
        "fullDays": list(full_days),
        "lunches": list(lunches),
    }
    if notes is not _UNSET:
        payload["notes"] = notes
    proposal_id = pid or f"{teacher}-P1"
    return {
        "key": key or proposal_id,
        "id": proposal_id,
        "teacherId": teacher,
        "at": at,
        "status": status,
        "counts": {"met": met},
        "payload": payload,
    }


def _rows(proposals: list[dict]) -> list[list]:
    return [["key", "json"], *[[item["key"], json.dumps(item)] for item in proposals]]


def _analyse(proposals: list[dict], answers=(), school: SchoolContext = SCHOOL):
    parsed = parse_proposal_sheet(_rows(proposals))
    return parsed, analyse_proposals(parsed, school, answers)


def _errors(analysis, code: str | None = None):
    return [
        issue
        for issue in analysis.issues
        if issue.severity == "error" and (code is None or issue.code == code)
    ]


def _warnings(analysis, code: str | None = None):
    return [
        issue
        for issue in analysis.issues
        if issue.severity == "warning" and (code is None or issue.code == code)
    ]


def test_expands_full_day_in_cell_buildings_and_lets_an_explicit_cell_win():
    proposal = _proposal(
        cells=(_cell(0, "E1-1", "extra"),),
        full_days=(_full(0),),
    )

    _, analysis = _analyse([proposal])

    assert analysis.can_commit is True
    assert analysis.counts == {
        "proposals": 1,
        "teachers": 1,
        "lessons": 0,
        "extras": 1,
        "roles": 0,
        "full_days": 1,
        "total_mode": 0,
    }
    [selection] = analysis.selected
    assert selection.marks == ((101, LESSONS_SCORE), (102, ADDITIONAL_SCORE))


def test_full_day_without_cells_marks_every_grid_building_and_a_site_narrows_it():
    without_cells = _proposal("P1", "A", full_days=(_full(0),))
    with_site = _proposal("P2", "B", full_days=(_full(0, site="P-2"),))

    _, analysis = _analyse([without_cells, with_site])

    by_teacher = {item.teacher_process: item for item in analysis.selected}
    assert by_teacher["P1"].marks == (
        (101, LESSONS_SCORE),
        (102, LESSONS_SCORE),
        (201, LESSONS_SCORE),
    )
    assert by_teacher["P2"].marks == ((201, LESSONS_SCORE),)


def test_full_day_with_cells_in_one_building_targets_only_that_building():
    proposal = _proposal(
        cells=(_cell(1, "P-2-0", "main"),),
        full_days=(_full(0),),
    )

    _, analysis = _analyse([proposal])

    [selection] = analysis.selected
    assert selection.marks == ((201, LESSONS_SCORE), (202, LESSONS_SCORE))


def test_full_day_at_a_building_without_own_grid_uses_the_first_grid():
    proposal = _proposal(full_days=(_full(0, site="EXT"),))

    _, analysis = _analyse([proposal])

    [selection] = analysis.selected
    assert selection.marks == ((101, LESSONS_SCORE), (102, LESSONS_SCORE))


def test_total_mode_marks_every_block_of_each_grid_building_once():
    proposal = _proposal("P1", mode="total")

    _, analysis = _analyse([proposal], school=_total_school())

    [selection] = analysis.selected
    assert len(selection.marks) == 15
    assert {score for _, score in selection.marks} == {LESSONS_SCORE}
    assert {timeslot for timeslot, _ in selection.marks} == {
        *range(101, 109),
        *range(201, 208),
    }
    assert analysis.counts["lessons"] == 0
    assert analysis.counts["total_mode"] == 1


def test_cells_in_two_buildings_land_in_each_building_grid():
    proposal = _proposal(
        cells=(
            _cell(0, "E1-0", "main"),
            _cell(1, "P-2-0", "roles"),
        )
    )

    _, analysis = _analyse([proposal])

    [selection] = analysis.selected
    assert selection.marks == ((101, LESSONS_SCORE), (202, ROLES_SCORE))
    assert analysis.counts["lessons"] == 1
    assert analysis.counts["roles"] == 1


def test_lunch_minutes_become_a_time_and_repeated_equal_lunch_is_deduplicated():
    proposal = _proposal(
        lunches=(
            _lunch(0, "E1", 12 * 60 + 30),
            _lunch(0, "E1", 12 * 60 + 30),
            _lunch(1, "P-2", 13 * 60),
        )
    )

    _, analysis = _analyse([proposal])

    [selection] = analysis.selected
    assert selection.lunches == ((0, time(12, 30)), (1, time(13, 0)))


def test_same_instant_with_two_offsets_is_a_tie_and_a_later_instant_wins():
    first = _proposal(
        "P1",
        "A",
        at="2026-09-01T10:00:00+01:00",
        cells=(_cell(0, "E1-0", "main"),),
    )
    second = _proposal(
        "P1",
        "B",
        at="2026-09-01T09:00:00+00:00",
        cells=(_cell(0, "E1-1", "extra"),),
    )
    text_earlier = _proposal(
        "P2",
        "C",
        at="2026-09-01T10:00:00+01:00",
        cells=(_cell(0, "E1-0", "main"),),
    )
    later_instant = _proposal(
        "P2",
        "D",
        at="2026-09-01T09:30:00+00:00",
        cells=(_cell(0, "P-2-0", "main"),),
    )

    _, tie = _analyse([first, second, text_earlier, later_instant])

    assert tie.can_commit is False
    assert len(tie.questions) == 1
    question = tie.questions[0]
    assert question.teacher_id == "P1"
    assert [option.proposal_id for option in question.options] == ["A", "B"]
    assert [(o.lessons, o.extras, o.roles) for o in question.options] == [(1, 0, 0), (0, 1, 0)]
    assert [item.teacher_process for item in tie.selected] == ["P2"]
    assert tie.selected[0].proposal_id == "D"
    assert tie.selected[0].marks == ((201, LESSONS_SCORE),)

    _, answered = _analyse([first, second, text_earlier, later_instant], answers=[("P1", "B")])

    assert answered.can_commit is True
    assert answered.questions == ()
    by_teacher = {item.teacher_process: item for item in answered.selected}
    assert by_teacher["P1"].proposal_id == "B"
    assert by_teacher["P1"].marks == ((102, ADDITIONAL_SCORE),)
    assert by_teacher["P2"].proposal_id == "D"


def test_an_answer_that_names_a_non_option_is_an_error():
    first = _proposal("P1", "A", cells=(_cell(0, "E1-0", "main"),))
    second = _proposal("P1", "B", cells=(_cell(0, "E1-1", "extra"),))

    _, foreign = _analyse([first, second], answers=[("P1", "OTHER")])
    _, unknown_teacher = _analyse([first, second], answers=[("P9", "A")])
    _, conflicting = _analyse([first, second], answers=[("P1", "A"), ("P1", "B")])

    assert foreign.can_commit is False and len(_errors(foreign, "answer_invalid")) == 1
    assert unknown_teacher.can_commit is False
    assert len(_errors(unknown_teacher, "answer_invalid")) == 1
    assert conflicting.can_commit is False
    assert len(_errors(conflicting, "answer_conflict")) == 1


def test_a_single_latest_proposal_accepts_only_its_own_answer():
    older = _proposal("P1", "A", at="2026-09-01T09:00:00+00:00")
    latest = _proposal("P1", "B", at="2026-09-01T10:00:00+00:00")

    _, accepted = _analyse([older, latest], answers=[("P1", "B")])
    _, refused = _analyse([older, latest], answers=[("P1", "A")])

    assert accepted.can_commit is True
    assert [item.proposal_id for item in accepted.selected] == ["B"]
    assert refused.can_commit is False
    assert _errors(refused, "answer_invalid")


def test_status_and_counts_not_met_are_ignored_with_one_warning_per_teacher():
    ignored_for_p1 = _proposal("P1", "A", status="draft")
    ignored_for_p1_too = _proposal("P1", "B", met=False)
    valid_p2 = _proposal("P2", "C", cells=(_cell(0, "E1-0", "main"),))
    ignored_p2 = _proposal("P2", "D", status="submitted", met=False)
    only_ignored_p3 = _proposal("P3", "E", status="withdrawn")

    _, analysis = _analyse(
        [ignored_for_p1, ignored_for_p1_too, valid_p2, ignored_p2, only_ignored_p3]
    )

    assert analysis.counts["proposals"] == 1
    assert analysis.counts["teachers"] == 1
    warnings = _warnings(analysis, "no_valid_proposal")
    assert [issue.line for issue in warnings] == [2, 6]
    assert [item.teacher_process for item in analysis.selected] == ["P2"]
    assert analysis.can_commit is True


def test_repeated_cell_with_different_kinds_is_an_error_and_equal_one_is_ignored():
    conflicting = _proposal(
        cells=(
            _cell(0, "E1-0", "main"),
            _cell(0, "E1-0", "extra"),
        )
    )
    repeated = _proposal(
        "P2",
        cells=(
            _cell(0, "E1-0", "main"),
            _cell(0, "E1-0", "main"),
        ),
    )

    _, conflict = _analyse([conflicting])
    _, same = _analyse([repeated])

    assert conflict.can_commit is False
    issue = _errors(conflict, "cell_conflict")[0]
    assert issue.line == 2
    assert issue.field == "payload.cells[1].kind"
    assert same.can_commit is True
    assert same.selected[0].marks == ((101, LESSONS_SCORE),)


def test_two_different_lunches_on_one_day_are_an_error():
    proposal = _proposal(
        lunches=(
            _lunch(0, "E1", 12 * 60),
            _lunch(0, "E1", 13 * 60),
        )
    )

    _, analysis = _analyse([proposal])

    assert analysis.can_commit is False
    issue = _errors(analysis, "lunch_conflict")[0]
    assert issue.line == 2
    assert issue.field == "payload.lunches[1].start"


@pytest.mark.parametrize("kind", ["kind", "mode", "week", "day", "slot", "site"])
def test_week_other_than_zero_and_other_unknown_values_are_errors(kind):
    if kind == "kind":
        proposal = _proposal(cells=(_cell(0, "E1-0", "unknown"),))
        code = "kind_invalid"
    elif kind == "mode":
        proposal = _proposal(mode="monthly")
        code = "mode_invalid"
    elif kind == "week":
        proposal = _proposal(cells=(_cell(0, "E1-0", "main", week=1),))
        code = "week_unsupported"
    elif kind == "day":
        proposal = _proposal(cells=(_cell(7, "E1-0", "main"),))
        code = "day_invalid"
    elif kind == "slot":
        proposal = _proposal(cells=(_cell(0, "BADSLOT", "main"),))
        code = "slot_invalid"
    else:
        proposal = _proposal(full_days=(_full(0, site="NOPE"),))
        code = "building_unknown"

    _, analysis = _analyse([proposal])

    issues = _errors(analysis, code)
    assert len(issues) == 1
    assert issues[0].line == 2
    assert issues[0].severity == "error"
    assert analysis.can_commit is False
    if kind == "week":
        assert "alternância de duas semanas" in issues[0].message
        assert "grelha do professor" in issues[0].message


def test_json_missing_fields_wrong_types_and_naive_at_are_errors():
    rows = [
        ["key", "json"],
        ["K", "{not json"],
        ["K", json.dumps({"id": "A", "teacherId": "P1", "at": AT, "status": "submitted"})],
        ["K", json.dumps({**_proposal("P1", "B"), "at": "2026-09-01T10:00:00"})],
        ["K", json.dumps({**_proposal("P1", "C"), "at": 42})],
    ]

    parsed = parse_proposal_sheet(rows)
    analysis = analyse_proposals(parsed, SCHOOL)
    errors = _errors(analysis)

    assert [issue.code for issue in errors] == [
        "json_invalid",
        "field_required",
        "field_required",
        "at_naive",
        "at_invalid",
    ]
    assert [issue.line for issue in errors] == [2, 3, 3, 4, 5]
    assert errors[0].field == "B2"
    assert {errors[1].field, errors[2].field} == {"counts", "key"}
    assert errors[3].field == "at"
    assert errors[4].field == "at"


def test_unknown_teacher_building_and_position_are_errors():
    unknown_teacher = _proposal("P9", "A")
    unknown_building = _proposal("P2", "B", cells=(_cell(0, "NOWHERE-0", "main"),))
    outside = _proposal("P3", "C", cells=(_cell(0, "E1-2", "main"),))

    _, analysis = _analyse([unknown_teacher, unknown_building, outside])

    teacher_issue = _errors(analysis, "teacher_unknown")[0]
    assert teacher_issue.line == 2
    assert teacher_issue.field == "teacherId"
    building_issue = _errors(analysis, "building_unknown")[0]
    assert building_issue.line == 3
    assert building_issue.field == "payload.cells[0].slot"
    position_issue = _errors(analysis, "slot_position_out_of_range")[0]
    assert position_issue.line == 4
    assert position_issue.field == "payload.cells[0].slot"
    assert analysis.selected == ()


def test_missing_propostas_sheet_and_bad_header_are_errors():
    missing = analyse_proposals(parse_proposal_sheet(None), SCHOOL)
    bad_header = analyse_proposals(parse_proposal_sheet([["A", "B"]]), SCHOOL)

    assert _errors(missing, "sheet_missing")[0].message == "O ficheiro não tem a folha PROPOSTAS."
    assert _errors(bad_header, "header_invalid")[0].line == 1


def test_notes_are_never_stored_or_returned():
    secret = "NOTA-SECRETA-QUE-NAO-PODE-SAIR"
    proposal = _proposal(notes=secret, cells=(_cell(0, "E1-0", "main"),))

    parsed, analysis = _analyse([proposal])

    assert secret not in repr(parsed)
    assert secret not in repr(analysis)
    assert all(secret not in issue.message for issue in analysis.issues)


def test_bad_notes_type_uses_the_plain_message_without_echoing_notes():
    proposal = _proposal(notes={"secret": "NAO-ECOAR"})

    _, analysis = _analyse([proposal])

    issue = _errors(analysis, "field_invalid")[0]
    assert issue.field == "payload.notes"
    assert issue.message == "As notas têm de ser texto."
    assert "NAO-ECOAR" not in issue.message


def test_superscript_very_long_position_and_deep_json_are_errors_not_crashes():
    long_position = "9" * 5000
    superscript = parse_proposal_sheet(_rows([_proposal(cells=(_cell(0, "E1-²", "main"),))]))
    long_digits = parse_proposal_sheet(
        _rows([_proposal(cells=(_cell(0, f"E1-{long_position}", "main"),))])
    )
    deep = '{"a":' * 100_000 + "1" + "}" * 100_000

    assert _errors(analyse_proposals(superscript, SCHOOL), "slot_invalid")[0].message == (
        "Use o formato CÓDIGO-POSIÇÃO, por exemplo E1-0."
    )
    assert _errors(analyse_proposals(long_digits, SCHOOL), "slot_invalid")
    deep_analysis = analyse_proposals(parse_proposal_sheet([["key", "json"], ["K", deep]]), SCHOOL)
    # Whether the parser reads this depth depends on the Python build; both ways it is refused.
    assert {issue.line for issue in _errors(deep_analysis)} == {2}


def test_counts_all_valid_proposals_as_written_in_the_file():
    older = _proposal(
        "P1",
        "A",
        at="2026-09-01T09:00:00+00:00",
        cells=(_cell(0, "E1-0", "main"),),
        full_days=(_full(1),),
    )
    latest = _proposal(
        "P1",
        "B",
        at="2026-09-01T10:00:00+00:00",
        mode="total",
        cells=(_cell(0, "E1-1", "extra"), _cell(1, "P-2-0", "roles")),
    )

    _, analysis = _analyse([older, latest])

    assert analysis.counts == {
        "proposals": 2,
        "teachers": 1,
        "lessons": 1,
        "extras": 1,
        "roles": 1,
        "full_days": 1,
        "total_mode": 1,
    }
    assert analysis.selected[0].proposal_id == "B"


def test_selection_changes_compares_visible_rows_week_two_lunch_flags_and_alternation():
    selection = TeacherSelection(
        teacher_id=11,
        teacher_process="P1",
        proposal_id="A",
        marks=((101, LESSONS_SCORE), (102, ADDITIONAL_SCORE)),
        lunches=((0, time(12, 30)),),
    )
    visible = frozenset({101, 102})
    same = StoredAvailability(
        submitted=True,
        alternation_start=None,
        marks=((101, 1, LESSONS_SCORE), (102, 1, ADDITIONAL_SCORE)),
        lunches=((0, 1, time(12, 30)),),
    )

    assert selection_changes(same, selection, visible) is False
    assert selection_changes(StoredAvailability(False, None), selection, visible) is True
    assert (
        selection_changes(
            StoredAvailability(True, None, ((101, 1, LESSONS_SCORE),)), selection, visible
        )
        is True
    )
    assert (
        selection_changes(
            StoredAvailability(True, None, same.marks, ((1, 1, time(12, 30)),)),
            selection,
            visible,
        )
        is True
    )
    assert (
        selection_changes(
            StoredAvailability(
                True,
                None,
                (*same.marks, (201, 2, LESSONS_SCORE)),
                same.lunches,
            ),
            selection,
            visible,
        )
        is True
    )
    # A week 1 mark of another grid version survives and does not count as a change.
    assert (
        selection_changes(
            StoredAvailability(
                True,
                None,
                (*same.marks, (301, 1, LESSONS_SCORE)),
                same.lunches,
            ),
            selection,
            visible,
        )
        is False
    )
    # A week 2 mark anywhere is removed when the alternation is cleared.
    assert (
        selection_changes(
            StoredAvailability(
                True,
                None,
                (*same.marks, (301, 2, LESSONS_SCORE)),
                same.lunches,
            ),
            selection,
            visible,
        )
        is True
    )
    # Identical marks with an alternation start still change the stored state.
    assert (
        selection_changes(
            StoredAvailability(True, date(2026, 9, 1), same.marks, same.lunches),
            selection,
            visible,
        )
        is True
    )


# Block count per weekday (0 = Monday) of two grids; Thursday has no block in "A".
_WEEK_BLOCKS = {"A": {0: 2, 1: 3, 2: 1, 4: 2}, "B": {0: 1, 2: 3}}


def _week_school() -> tuple[SchoolContext, dict[int, tuple[str, int, int]]]:
    buildings = []
    places: dict[int, tuple[str, int, int]] = {}
    timeslot_id = 0
    for building_id, (code, days) in enumerate(_WEEK_BLOCKS.items(), start=1):
        blocks = []
        for day, count in days.items():
            for position in range(count):
                timeslot_id += 1
                blocks.append(GridBlock(timeslot_id, day))
                places[timeslot_id] = (code, day, position)
        buildings.append(GridBuilding(building_id, code, True, tuple(blocks)))
    teachers = {"P1": TeacherInfo(11, "Ana Exemplo")}
    return SchoolContext(teachers, tuple(buildings)), places


def _placed(selection: TeacherSelection, places: dict) -> set[tuple[str, int, int, int]]:
    return {(*places[timeslot_id], score) for timeslot_id, score in selection.marks}


def test_a_position_counts_only_the_blocks_of_the_cell_weekday():
    school, places = _week_school()
    proposal = _proposal(
        cells=(
            _cell(0, "A-0", "main"),
            _cell(0, "B-0", "roles"),
            _cell(1, "A-0", "extra"),
            _cell(1, "A-2", "main"),
            _cell(2, "A-0", "roles"),
            _cell(2, "B-2", "extra"),
            _cell(4, "A-1", "main"),
        ),
        lunches=(_lunch(2, "A", 12 * 60), _lunch(4, "B", 13 * 60)),
    )

    _, analysis = _analyse([proposal], school=school)

    assert analysis.issues == ()
    [selection] = analysis.selected
    assert _placed(selection, places) == {
        ("A", 0, 0, LESSONS_SCORE),
        ("B", 0, 0, ROLES_SCORE),
        ("A", 1, 0, ADDITIONAL_SCORE),
        ("A", 1, 2, LESSONS_SCORE),
        ("A", 2, 0, ROLES_SCORE),
        ("B", 2, 2, ADDITIONAL_SCORE),
        ("A", 4, 1, LESSONS_SCORE),
    }
    assert selection.lunches == ((2, time(12, 0)), (4, time(13, 0)))


def test_a_full_day_after_monday_marks_that_day_and_its_explicit_cell_wins():
    school, places = _week_school()
    proposal = _proposal(cells=(_cell(1, "A-1", "extra"),), full_days=(_full(1),))

    _, analysis = _analyse([proposal], school=school)

    [selection] = analysis.selected
    assert _placed(selection, places) == {
        ("A", 1, 0, LESSONS_SCORE),
        ("A", 1, 1, ADDITIONAL_SCORE),
        ("A", 1, 2, LESSONS_SCORE),
    }


@pytest.mark.parametrize(
    ("day", "slot"),
    [(2, "A-1"), (0, "A-2"), (3, "A-0"), (1, "B-0")],
    ids=["shorter-day", "past-monday", "day-without-blocks", "building-without-that-day"],
)
def test_a_position_outside_the_weekday_of_the_cell_is_out_of_range(day, slot):
    school, _ = _week_school()

    _, analysis = _analyse([_proposal(cells=(_cell(day, slot, "main"),))], school=school)

    assert [issue.code for issue in analysis.issues] == ["slot_position_out_of_range"]
    assert analysis.selected == ()


def test_the_same_block_with_two_kinds_conflicts_on_any_weekday():
    school, _ = _week_school()
    proposal = _proposal(cells=(_cell(4, "A-1", "main"), _cell(4, "A-1", "extra")))

    _, analysis = _analyse([proposal], school=school)

    assert [issue.code for issue in analysis.issues] == ["cell_conflict"]


@pytest.mark.parametrize(
    "full_day",
    [_full(3), _full(1, site="B")],
    ids=["no-building-has-the-day", "the-site-lacks-the-day"],
)
def test_a_full_day_without_blocks_is_an_error(full_day):
    school, _ = _week_school()

    _, analysis = _analyse(
        [_proposal(cells=(_cell(0, "A-0", "main"),), full_days=(_full(0), full_day))],
        school=school,
    )

    [issue] = analysis.issues
    assert (issue.code, issue.line, issue.field) == (
        "full_day_without_blocks",
        2,
        "payload.fullDays[1].day",
    )
    assert analysis.can_commit is False
    assert analysis.selected == ()


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"mode": "total"}, "payload.mode"),
        ({"full_days": (_full(0),)}, "payload.fullDays[0].day"),
    ],
    ids=["total", "full-day"],
)
def test_a_school_without_a_grid_cannot_expand_total_mode_or_a_full_day(changes, field):
    school = SchoolContext({"P1": TeacherInfo(11, "Ana Exemplo")}, ())

    _, analysis = _analyse([_proposal(**changes)], school=school)

    [issue] = analysis.issues
    assert (issue.code, issue.line, issue.field) == ("full_day_without_blocks", 2, field)
    assert analysis.can_commit is False


def test_a_tie_between_total_mode_and_full_days_shows_the_difference():
    total = _proposal("P1", "A", mode="total")
    full_days = _proposal("P1", "B", full_days=(_full(0), _full(1)))

    _, analysis = _analyse([total, full_days])

    [question] = analysis.questions
    assert [
        (option.proposal_id, option.total_mode, option.full_days) for option in question.options
    ] == [("A", True, 0), ("B", False, 2)]


def test_an_identical_row_of_the_same_proposal_counts_once():
    row = _proposal("P1", "A", cells=(_cell(0, "E1-0", "main"),))
    other_offset = {**row, "at": "2026-09-01T09:00:00+00:00"}

    _, analysis = _analyse([row, row, other_offset])

    assert analysis.issues == ()
    assert analysis.questions == ()
    assert analysis.counts["proposals"] == 1
    assert analysis.counts["lessons"] == 1
    assert [item.proposal_id for item in analysis.selected] == ["A"]


def test_two_different_rows_with_one_proposal_id_at_one_instant_are_an_error():
    first = _proposal("P1", "A", cells=(_cell(0, "E1-0", "main"),))
    second = _proposal("P1", "A", cells=(_cell(0, "E1-1", "main"),))

    _, analysis = _analyse([first, second])

    [issue] = analysis.issues
    assert (issue.code, issue.line, issue.field) == ("proposal_id_repeated", 3, "id")
    assert analysis.questions == ()
    assert analysis.can_commit is False
