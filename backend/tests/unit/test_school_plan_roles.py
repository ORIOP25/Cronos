"""Pure rules for the DSD role hours (W24, S14)."""

import pytest

from app.core.exceptions import AppError
from app.services import school_plan_writer
from app.services.school_plan_policy import (
    PlanRole,
    PlanTeacher,
    SchoolPlan,
    parse_school_plan,
)
from tests._support.school_workbooks import school_plan_sheets

ROLE_COLUMNS = {"DT": 8, "DC": 11, "Outros": 13}


def _sheets_with_roles(columns: dict[str, int] | None = None):
    columns = ROLE_COLUMNS if columns is None else columns
    sheets = school_plan_sheets(classes=2, teachers=2, subjects_per_class=1)
    width = max([len(sheets["DSD"][0]), *(column + 1 for column in columns.values())])
    for row in sheets["DSD"]:
        if len(row) < width:
            row.extend([""] * (width - len(row)))
    for label, column in columns.items():
        sheets["DSD"][0][column] = label
    for row in sheets["DSD"][1:]:
        for column in columns.values():
            row[column] = ""
    return sheets, columns


def _put(row, columns: dict[str, int], values: dict[str, object]) -> None:
    for label, value in values.items():
        row[columns[label]] = value


def _errors(parsed):
    return [issue for issue in parsed.issues if issue.severity == "error"]


def test_reads_dsd_role_columns_by_header_and_converts_hours_to_minutes():
    sheets, columns = _sheets_with_roles({" dT ": 8, "dc": 11, " outros ": 13})
    _put(sheets["DSD"][1], columns, {" dT ": 80, "dc": "40,5", " outros ": "0"})
    _put(sheets["DSD"][2], columns, {" dT ": "", "dc": 0, " outros ": 12.5})

    parsed = parse_school_plan(sheets)

    assert _errors(parsed) == []
    assert parsed.plan.role_codes == ("DT", "DC", "OUTROS")
    assert parsed.plan.teachers[0].roles == (
        PlanRole("DT", 4800),
        PlanRole("DC", 2430),
    )
    assert parsed.plan.teachers[1].roles == (PlanRole("OUTROS", 750),)


def test_role_headers_are_found_by_name_at_any_column():
    sheets, columns = _sheets_with_roles({"DT": 2, "DC": 17, "Outros": 20})
    _put(sheets["DSD"][1], columns, {"DT": 10, "DC": 0, "Outros": 4})

    parsed = parse_school_plan(sheets)

    assert _errors(parsed) == []
    assert parsed.plan.role_codes == ("DT", "DC", "OUTROS")
    assert parsed.plan.teachers[0].roles == (PlanRole("DT", 600), PlanRole("OUTROS", 240))


def test_role_headers_accept_the_full_names_with_accents_and_case():
    sheets, columns = _sheets_with_roles(
        {" Direção de Turma ": 8, "direcao de curso": 11, "OUTROS": 13}
    )
    _put(sheets["DSD"][1], columns, {" Direção de Turma ": 80, "direcao de curso": 25})

    parsed = parse_school_plan(sheets)

    assert _errors(parsed) == []
    assert parsed.plan.teachers[0].roles == (
        PlanRole("DT", 4800),
        PlanRole("DC", 1500),
    )


def test_error_references_use_two_letter_columns_beyond_z():
    sheets, columns = _sheets_with_roles({"DT": 26, "DC": 27, "Outros": 28})
    _put(sheets["DSD"][1], columns, {"DT": -1, "DC": "muitas", "Outros": 0})

    parsed = parse_school_plan(sheets)

    assert sorted((issue.code, issue.field) for issue in _errors(parsed)) == [
        ("role_hours_invalid", "AA2"),
        ("role_hours_invalid", "AB2"),
    ]


def test_zero_and_blank_role_hours_are_ignored_without_an_issue():
    sheets, columns = _sheets_with_roles()
    _put(sheets["DSD"][1], columns, {"DT": 0, "DC": "", "Outros": "0"})
    _put(sheets["DSD"][2], columns, {"DT": None, "DC": " ", "Outros": 0.0})

    parsed = parse_school_plan(sheets)

    assert parsed.issues == ()
    assert all(teacher.roles == () for teacher in parsed.plan.teachers)


def test_negative_or_non_numeric_role_hours_are_errors_on_their_cell():
    sheets, columns = _sheets_with_roles()
    _put(sheets["DSD"][1], columns, {"DT": -1, "DC": "muitas", "Outros": 0})
    _put(sheets["DSD"][2], columns, {"DT": "NaN", "DC": 10, "Outros": 0})

    parsed = parse_school_plan(sheets)

    assert sorted((issue.code, issue.field) for issue in _errors(parsed)) == [
        ("role_hours_invalid", "I2"),
        ("role_hours_invalid", "I3"),
        ("role_hours_invalid", "L2"),
    ]
    assert parsed.plan.teachers[0].roles == ()
    assert parsed.plan.teachers[1].roles == (PlanRole("DC", 600),)


def test_a_workbook_without_role_headers_keeps_no_roles_and_no_errors():
    parsed = parse_school_plan(school_plan_sheets(classes=2, teachers=2))

    assert _errors(parsed) == []
    assert parsed.plan.role_codes == ()
    assert all(teacher.roles == () for teacher in parsed.plan.teachers)


def test_repeated_teacher_rows_are_refused_so_role_hours_are_not_counted_twice():
    sheets, columns = _sheets_with_roles()
    _put(sheets["DSD"][1], columns, {"DT": 80})
    _put(sheets["DSD"][2], columns, {"DT": 80})
    sheets["DSD"][2][0] = sheets["DSD"][1][0]

    parsed = parse_school_plan(sheets)

    assert [issue.code for issue in _errors(parsed)] == ["process_number_repeated"]
    assert len(parsed.plan.teachers) == 1
    assert parsed.plan.teachers[0].roles == (PlanRole("DT", 4800),)


def test_writer_aggregates_duplicate_role_entries_and_skips_non_positive_ones():
    plan = SchoolPlan(
        teachers=(
            PlanTeacher(
                row=2,
                process_number="00001",
                name="Professor A",
                annual_minutes=None,
                active=True,
                roles=(
                    PlanRole("DT", 3600),
                    PlanRole("DT", 1200),
                    PlanRole("DC", 600),
                    PlanRole("DIRECAO", 999),
                ),
            ),
            PlanTeacher(
                row=3,
                process_number="00002",
                name="Professor B",
                annual_minutes=None,
                active=True,
                roles=(PlanRole("DT", 0), PlanRole("DC", -60), PlanRole("OUTROS", 0)),
            ),
        ),
        modules=(),
        abbreviations=(),
        role_codes=("DT", "DC", "OUTROS"),
    )
    role_type_ids = {"DT": 11, "DC": 12, "OUTROS": 13}

    rows = school_plan_writer._role_rows(
        7, plan, {"00001": 21, "00002": 22, "99999": 23}, role_type_ids
    )

    assert rows == [
        {
            "organization_id": 7,
            "teacher_id": 21,
            "role_type_id": 11,
            "annual_minutes": 4800,
            "protected": False,
            "class_id": None,
            "course_id": None,
            "source": "dsd_import",
        },
        {
            "organization_id": 7,
            "teacher_id": 21,
            "role_type_id": 12,
            "annual_minutes": 600,
            "protected": False,
            "class_id": None,
            "course_id": None,
            "source": "dsd_import",
        },
    ]


def test_writer_replacement_scope_only_targets_imported_teachers_and_role_types():
    plan = SchoolPlan(
        teachers=(
            PlanTeacher(2, "00001", "Professor A", None, True, (PlanRole("DT", 3600),)),
            PlanTeacher(3, "00002", "Professor B", None, True, ()),
        ),
        modules=(),
        abbreviations=(),
        role_codes=("DT", "DC"),
    )

    scope = school_plan_writer._role_scope(
        plan, {"00001": 21, "00002": 22}, {"DT": 11, "DC": 12, "OUTROS": 13}
    )

    assert scope == ((21, 22), (11, 12))


def test_writer_resolves_active_role_types_by_folded_code_and_default_name():
    role_types = [
        (11, "cargo_turma", "Direção de turma"),
        (12, "dc", "Direção de curso"),
        (13, "Outros", "Outros"),
    ]

    assert school_plan_writer._resolve_role_type_ids(role_types, ("DT", "DC", "OUTROS")) == {
        "DT": 11,
        "DC": 12,
        "OUTROS": 13,
    }


def test_writer_rejects_an_unresolved_dsd_role_code():
    with pytest.raises(AppError) as exc_info:
        school_plan_writer._resolve_role_type_ids([(13, "Outros", "Outros")], ("DT", "OUTROS"))

    assert exc_info.value.code == "role_type_not_found"
    assert "DT" in exc_info.value.detail
