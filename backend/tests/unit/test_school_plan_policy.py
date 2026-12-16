import datetime

import pytest

from app.services.school_plan_policy import parse_school_plan
from app.services.workbook_reader import CellError
from tests._support.school_workbooks import school_plan_sheets


def _parse(sheets):
    return parse_school_plan(sheets)


def _issues(sheets, code):
    return [issue for issue in _parse(sheets).issues if issue.code == code]


def _row(sheets, index=1):
    return sheets["Matrizes"][index]


def test_recognises_and_parses_the_generated_plan():
    sheets = school_plan_sheets(classes=2, teachers=3, inactive_teachers=1)
    parsed = _parse(sheets)
    assert parsed.recognised
    assert [i for i in parsed.issues if i.severity == "error"] == []
    assert [t.name for t in parsed.plan.teachers] == [
        "Professor 000",
        "Professor 001",
        "Professor 002",
    ]
    assert [t.active for t in parsed.plan.teachers] == [True, True, False]
    assert parsed.plan.teachers[0].process_number == "00001"
    first = parsed.plan.modules[0]
    assert (first.class_code, first.course, first.grade, first.row) == ("10ABC-G00", "ABC", 10, 2)
    assert first.minutes == 6 * 60
    assert [m.row for m in parsed.plan.modules] == sorted(m.row for m in parsed.plan.modules)
    assert parsed.plan.abbreviations[0].subject == "Disciplina 00"


def test_workbook_without_the_three_sheets_is_not_recognised():
    sheets = school_plan_sheets()
    del sheets["Abreviaturas"]
    parsed = _parse(sheets)
    assert not parsed.recognised
    assert parsed.plan is None
    assert parsed.issues == ()


def test_changed_header_reports_the_exact_cell_and_the_expected_value():
    sheets = school_plan_sheets()
    sheets["Matrizes"][0][6] = "Tempo"
    [issue] = _issues(sheets, "header_mismatch")
    assert (issue.resource, issue.line, issue.field, issue.severity) == (
        "Matrizes",
        1,
        "G1",
        "error",
    )
    assert "Horas" in issue.message


def test_headers_ignore_case_and_extra_spaces():
    sheets = school_plan_sheets()
    sheets["Matrizes"][0][5] = "  módulos/ufcd "
    sheets["DSD"][0][1] = "Docente:   NOME"
    assert _issues(sheets, "header_mismatch") == []


def test_unknown_teacher_name_is_an_error_on_its_cell():
    sheets = school_plan_sheets()
    _row(sheets)[7] = "Ninguém"
    [issue] = _issues(sheets, "teacher_unknown")
    assert (issue.resource, issue.line, issue.field) == ("Matrizes", 2, "H2")


def test_repeated_teacher_name_is_an_error_when_a_module_uses_it():
    sheets = school_plan_sheets(teachers=2)
    sheets["DSD"][2][1] = sheets["DSD"][1][1]
    _row(sheets)[7] = sheets["DSD"][1][1]
    assert _issues(sheets, "teacher_name_repeated")


def test_teacher_name_matches_ignoring_case_and_spaces():
    sheets = school_plan_sheets()
    _row(sheets)[7] = "  PROFESSOR   000 "
    assert _issues(sheets, "teacher_unknown") == []


def test_blank_class_subject_or_module_code_are_errors():
    sheets = school_plan_sheets()
    _row(sheets, 1)[2] = ""
    _row(sheets, 2)[3] = " "
    _row(sheets, 3)[4] = None
    fields = sorted(i.field for i in _issues(sheets, "field_required"))
    assert fields == ["C2", "D3", "E4"]


def test_hours_must_be_whole_or_half_and_not_negative():
    sheets = school_plan_sheets()
    _row(sheets, 1)[6] = 7.3
    _row(sheets, 2)[6] = -1
    _row(sheets, 3)[6] = "muitas"
    _row(sheets, 4)[6] = 7.5
    _row(sheets, 5)[6] = "8,5"
    _row(sheets, 6)[6] = 0
    assert sorted(i.field for i in _issues(sheets, "hours_invalid")) == ["G2", "G3", "G4"]
    modules = _parse(sheets).plan.modules
    assert [m.minutes for m in modules if m.row in (5, 6, 7)] == [450, 510, 0]


def test_not_a_number_is_an_invalid_value_not_a_crash():
    sheets = school_plan_sheets()
    _row(sheets)[6] = "NaN"
    _row(sheets)[1] = "Infinity"
    assert _issues(sheets, "hours_invalid") and _issues(sheets, "grade_invalid")


def test_repeated_module_in_the_same_class_and_subject_is_an_error():
    sheets = school_plan_sheets()
    sheets["Matrizes"].insert(2, list(_row(sheets)))
    [issue] = _issues(sheets, "module_repeated")
    assert issue.line == 3


def test_repeated_process_number_is_an_error():
    sheets = school_plan_sheets(teachers=2)
    sheets["DSD"][2][0] = sheets["DSD"][1][0]
    [issue] = _issues(sheets, "process_number_repeated")
    assert (issue.resource, issue.field) == ("DSD", "A3")


def test_numeric_process_number_becomes_its_integer_text():
    sheets = school_plan_sheets()
    sheets["DSD"][1][0] = 1234.0
    assert _parse(sheets).plan.teachers[0].process_number == "1234"


def test_text_longer_than_the_database_columns_is_an_error():
    sheets = school_plan_sheets()
    _row(sheets, 1)[3] = "D" * 101
    _row(sheets, 2)[4] = "M" * 51
    _row(sheets, 3)[5] = "N" * 151
    assert sorted(i.field for i in _issues(sheets, "text_too_long")) == ["D2", "E3", "F4"]


def test_grade_outside_class_range_is_an_error():
    sheets = school_plan_sheets()
    _row(sheets)[1] = 9
    [issue] = _issues(sheets, "grade_invalid")
    assert issue.field == "B2"


def test_blank_teacher_in_the_matrix_is_a_warning_and_the_module_keeps_no_teacher():
    sheets = school_plan_sheets()
    _row(sheets)[7] = ""
    [issue] = _issues(sheets, "module_without_teacher")
    assert (issue.severity, issue.field) == ("warning", "H2")
    assert _parse(sheets).plan.modules[0].teacher_process is None


def test_module_of_an_inactive_teacher_is_a_warning():
    sheets = school_plan_sheets(teachers=2, inactive_teachers=2)
    assert _issues(sheets, "teacher_inactive")
    assert all(i.severity == "warning" for i in _issues(sheets, "teacher_inactive"))


def test_fully_blank_rows_are_skipped():
    sheets = school_plan_sheets()
    sheets["Matrizes"].insert(2, [])
    sheets["Matrizes"].insert(3, ["", None, " "])
    parsed = _parse(sheets)
    assert [i for i in parsed.issues if i.severity == "error"] == []
    assert len(parsed.plan.modules) == len(school_plan_sheets()["Matrizes"]) - 1


def test_annual_load_that_differs_from_the_sum_of_hours_is_a_warning_with_both_values():
    sheets = school_plan_sheets(teachers=2)
    sheets["DSD"][1][5] = 99
    [issue] = _issues(sheets, "annual_load_differs")
    assert (issue.severity, issue.field) == ("warning", "F2")
    assert "99" in issue.message


def test_only_abbreviations_of_subjects_in_the_matrix_are_kept():
    sheets = school_plan_sheets(noise_abbreviations=50)
    parsed = _parse(sheets)
    assert all(a.subject.startswith("Disciplina") for a in parsed.plan.abbreviations)
    assert [i for i in parsed.issues if i.severity == "error"] == []


@pytest.mark.parametrize("hours", ["1e30", "1e40", "1e20", 20000, "10001"])
def test_absurd_hours_are_an_invalid_value_not_a_crash(hours):
    sheets = school_plan_sheets()
    _row(sheets)[6] = hours
    assert [i.field for i in _issues(sheets, "hours_invalid")] == ["G2"]


@pytest.mark.parametrize("grade", ["1e99999999999", "1e400", 10.7, "11.5", True])
def test_absurd_or_fractional_grade_is_refused_not_truncated(grade):
    sheets = school_plan_sheets()
    _row(sheets)[1] = grade
    assert [i.field for i in _issues(sheets, "grade_invalid")] == ["B2"]


def test_a_grade_written_as_a_decimal_integer_is_accepted():
    sheets = school_plan_sheets()
    _row(sheets)[1] = "11.0"
    assert _issues(sheets, "grade_invalid") == []


def test_annual_load_that_is_not_a_number_is_a_warning_on_its_cell():
    sheets = school_plan_sheets(teachers=2)
    sheets["DSD"][1][5] = "muitas"
    [issue] = _issues(sheets, "annual_load_invalid")
    assert (issue.severity, issue.resource, issue.field) == ("warning", "DSD", "F2")
    sheets["DSD"][2][5] = ""
    assert len(_issues(sheets, "annual_load_invalid")) == 1


def test_error_cell_in_a_read_column_is_an_error_on_that_cell():
    sheets = school_plan_sheets()
    sheets["Matrizes"][9][6] = CellError("#N/A")
    sheets["DSD"][1][21] = CellError("#REF!")
    parsed = _parse(sheets)
    assert sorted((i.resource, i.field) for i in parsed.issues if i.code == "error_cell") == [
        ("DSD", "V2"),
        ("Matrizes", "G10"),
    ]
    assert all(i.severity == "error" for i in parsed.issues)
    assert not [i for i in parsed.issues if i.code != "error_cell"]


def test_error_cells_in_ignored_places_do_not_matter():
    sheets = school_plan_sheets(teachers=2)
    sheets["DSD"][1][2] = CellError("#N/A")
    sheets["Matrizes"][1][0] = CellError("#N/A")
    sheets["Outra"] = [[CellError("#N/A")]]
    sheets["Abreviaturas"].append(["", "Outra disciplina", CellError("#N/A")])
    assert [i for i in _parse(sheets).issues if i.severity == "error"] == []


def test_error_cell_in_the_abbreviation_of_a_used_subject_is_an_error():
    sheets = school_plan_sheets()
    sheets["Abreviaturas"][1][2] = CellError("#N/A")
    assert [i.field for i in _issues(sheets, "error_cell")] == ["C2"]


@pytest.mark.parametrize(
    "value", [datetime.date(2026, 1, 1), datetime.datetime(2026, 1, 1, 8), True, 12.5]
)
@pytest.mark.parametrize("column", [2, 3, 4, 5])
def test_date_boolean_or_fractional_number_in_a_matrix_text_column_is_an_error(column, value):
    sheets = school_plan_sheets()
    _row(sheets)[column] = value
    [issue] = _issues(sheets, "text_cell_invalid")
    assert (issue.resource, issue.severity, issue.field) == (
        "Matrizes",
        "error",
        f"{'ABCDEFGH'[column]}2",
    )


@pytest.mark.parametrize("column", [0, 1])
def test_date_in_a_teacher_text_column_is_an_error(column):
    sheets = school_plan_sheets()
    sheets["DSD"][1][column] = datetime.date(2026, 1, 1)
    assert [i.field for i in _issues(sheets, "text_cell_invalid")] == [f"{'AB'[column]}2"]


def test_boolean_in_an_abbreviation_text_column_is_an_error():
    sheets = school_plan_sheets()
    sheets["Abreviaturas"][1][2] = False
    assert [i.field for i in _issues(sheets, "text_cell_invalid")] == ["C2"]


def test_blank_module_name_uses_the_module_code_with_a_warning():
    sheets = school_plan_sheets()
    _row(sheets)[5] = ""
    [issue] = _issues(sheets, "module_name_blank")
    assert (issue.severity, issue.field) == ("warning", "F2")
    assert _parse(sheets).plan.modules[0].name == _row(sheets)[4]
    assert _issues(sheets, "field_required") == []


def test_teacher_row_with_an_error_does_not_make_its_modules_fail_too():
    sheets = school_plan_sheets(teachers=2)
    sheets["DSD"][1][0] = ""
    parsed = _parse(sheets)
    assert [i.field for i in parsed.issues if i.severity == "error"] == ["A2"]
