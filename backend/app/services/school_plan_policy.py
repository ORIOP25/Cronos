"""Pure rules for the school plan workbook: recognise it, validate it, parse it.

Input is the plain rows of ``workbook_reader`` (row ``n`` of a sheet is ``rows[n - 1]``). There is
no database here. Issues use the sheet name as resource, the Excel row as line and the cell
reference as field.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from app.services.bulk_import_policy import BulkImportIssue

DSD = "DSD"
MATRIX = "Matrizes"
ABBREVIATIONS = "Abreviaturas"

# Zero-based column positions and their exact headers.
HEADERS: dict[str, dict[int, str]] = {
    DSD: {0: "Número de Processo", 1: "Docente: Nome", 5: "Carga anual", 21: "Ativo"},
    MATRIX: {
        1: "Ano",
        2: "Curso",
        3: "Disciplina",
        4: "N.º",
        5: "Módulos/UFCD",
        6: "Horas",
        7: "Docente",
    },
    ABBREVIATIONS: {1: "Disciplina", 2: "Abreviatura E-Schooling"},
}

MIN_GRADE = 10
MAX_GRADE = 12
# Database column sizes.
MAX_CLASS_CODE = 100
MAX_COURSE = 10
MAX_SUBJECT = 100
MAX_MODULE_CODE = 50
MAX_MODULE_NAME = 150
MAX_TEACHER_NAME = 150
MAX_PROCESS_NUMBER = 40
MAX_ABBREVIATION = 50
_ACTIVE = "sim"
_REQUIRED = "Campo obrigatório."


@dataclass(frozen=True)
class PlanTeacher:
    row: int
    process_number: str
    name: str
    annual_minutes: int | None
    active: bool


@dataclass(frozen=True)
class PlanModule:
    row: int
    grade: int
    course: str
    class_code: str
    subject: str
    code: str
    name: str
    minutes: int
    teacher_process: str | None
    teacher_name: str | None
    teacher_active: bool


@dataclass(frozen=True)
class SubjectAbbreviation:
    row: int
    subject: str
    abbreviation: str


@dataclass(frozen=True)
class SchoolPlan:
    teachers: tuple[PlanTeacher, ...]
    modules: tuple[PlanModule, ...]
    abbreviations: tuple[SubjectAbbreviation, ...]


@dataclass(frozen=True)
class SchoolPlanParse:
    recognised: bool
    plan: SchoolPlan | None
    issues: tuple[BulkImportIssue, ...]


Sheets = Mapping[str, Sequence[Sequence[object]]]


def _key(value: object) -> str:
    return re.sub(r"\s+", " ", _text(value)).casefold()


def _text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _cell(row: Sequence[object], column: int) -> object:
    return row[column] if column < len(row) else None


def _ref(column: int, line: int) -> str:
    return f"{chr(ord('A') + column)}{line}"


def _is_blank(row: Sequence[object]) -> bool:
    return all(_text(value) == "" for value in row)


class _Issues:
    def __init__(self, sheet: str) -> None:
        self.sheet = sheet
        self.items: list[BulkImportIssue] = []

    def add(
        self, severity: str, code: str, line: int | None, column: int | None, message: str
    ) -> None:
        field = None if column is None or line is None else _ref(column, line)
        self.items.append(BulkImportIssue(code, severity, self.sheet, line, field, message))  # type: ignore[arg-type]

    def error(self, code: str, line: int, column: int, message: str) -> None:
        self.add("error", code, line, column, message)

    def warning(self, code: str, line: int, column: int, message: str) -> None:
        self.add("warning", code, line, column, message)


def _sheet_by_name(sheets: Sheets) -> dict[str, Sequence[Sequence[object]]]:
    by_key = {_key(name): rows for name, rows in sheets.items()}
    return {name: by_key[_key(name)] for name in HEADERS if _key(name) in by_key}


def _check_headers(name: str, rows: Sequence[Sequence[object]], issues: _Issues) -> None:
    first = rows[0] if rows else ()
    for column, expected in HEADERS[name].items():
        if _key(_cell(first, column)) != _key(expected):
            issues.error(
                "header_mismatch",
                1,
                column,
                f"Cabeçalho inesperado em {_ref(column, 1)}: esperado '{expected}'.",
            )


def _minutes(value: object) -> int | None:
    """Hours as a whole or half number, not negative, in minutes."""
    try:
        hours = Decimal(_text(value).replace(",", "."))
    except InvalidOperation:
        return None
    if not hours.is_finite() or hours < 0 or hours * 2 != hours * 2 // 1:
        return None
    return int(hours * 60)


def _grade(value: object) -> int | None:
    try:
        grade = int(Decimal(_text(value)))
    except (InvalidOperation, ValueError, OverflowError):
        return None
    return grade if MIN_GRADE <= grade <= MAX_GRADE else None


def _too_long(issues: _Issues, text: str, limit: int, line: int, column: int) -> bool:
    if len(text) <= limit:
        return False
    issues.error("text_too_long", line, column, f"Texto com mais de {limit} caracteres.")
    return True


def _parse_teachers(rows: Sequence[Sequence[object]], issues: _Issues) -> list[PlanTeacher]:
    teachers: list[PlanTeacher] = []
    seen: dict[str, int] = {}
    for line, row in enumerate(rows[1:], start=2):
        if _is_blank(row):
            continue
        process, name = _text(_cell(row, 0)), _text(_cell(row, 1))
        ok = True
        for column, text, limit in ((0, process, MAX_PROCESS_NUMBER), (1, name, MAX_TEACHER_NAME)):
            if not text:
                issues.error("field_required", line, column, _REQUIRED)
                ok = False
            elif _too_long(issues, text, limit, line, column):
                ok = False
        if process and process in seen:
            issues.error(
                "process_number_repeated",
                line,
                0,
                f"Número de processo repetido (linha {seen[process]}).",
            )
            ok = False
        seen.setdefault(process, line)
        load = _minutes(_cell(row, 5)) if _text(_cell(row, 5)) else None
        if ok:
            teachers.append(PlanTeacher(line, process, name, load, _key(_cell(row, 21)) == _ACTIVE))
    return teachers


def _teachers_by_name(teachers: Sequence[PlanTeacher]) -> dict[str, list[PlanTeacher]]:
    by_name: dict[str, list[PlanTeacher]] = defaultdict(list)
    for teacher in teachers:
        by_name[_key(teacher.name)].append(teacher)
    return by_name


def _resolve_teacher(
    row: Sequence[object], line: int, by_name: dict[str, list[PlanTeacher]], issues: _Issues
) -> tuple[bool, PlanTeacher | None]:
    """(row is usable, teacher). A blank or inactive teacher is only a warning."""
    name = _text(_cell(row, 7))
    if not name:
        issues.warning("module_without_teacher", line, 7, "Módulo sem docente: fica sem docente.")
        return True, None
    candidates = by_name.get(_key(name), [])
    if len(candidates) != 1:
        code = "teacher_name_repeated" if candidates else "teacher_unknown"
        text = (
            "Há vários docentes com este nome."
            if candidates
            else "Docente não existe na folha DSD."
        )
        issues.error(code, line, 7, text)
        return False, None
    if not candidates[0].active:
        issues.warning(
            "teacher_inactive", line, 7, "Docente inativo: o módulo mantém este docente."
        )
    return True, candidates[0]


def _parse_module(
    row: Sequence[object], line: int, by_name: dict[str, list[PlanTeacher]], issues: _Issues
) -> PlanModule | None:
    ok = True
    grade = _grade(_cell(row, 1))
    if grade is None:
        issues.error("grade_invalid", line, 1, f"O ano tem de ser {MIN_GRADE}, 11 ou {MAX_GRADE}.")
        ok = False
    texts = {column: _text(_cell(row, column)) for column in (2, 3, 4, 5)}
    limits = {2: MAX_CLASS_CODE, 3: MAX_SUBJECT, 4: MAX_MODULE_CODE, 5: MAX_MODULE_NAME}
    for column in (2, 3, 4):
        if not texts[column]:
            issues.error("field_required", line, column, _REQUIRED)
            ok = False
    course = texts[2].split("-", 1)[0].strip()
    class_code = f"{grade}{texts[2]}" if grade else ""
    for column, text in texts.items():
        ok = (
            not _too_long(issues, class_code if column == 2 else text, limits[column], line, column)
            and ok
        )
    ok = not _too_long(issues, course, MAX_COURSE, line, 2) and ok
    minutes = _minutes(_cell(row, 6))
    if minutes is None:
        issues.error(
            "hours_invalid",
            line,
            6,
            "As horas têm de ser um número inteiro ou meio, sem negativos.",
        )
        ok = False
    teacher_ok, teacher = _resolve_teacher(row, line, by_name, issues)
    if not (ok and teacher_ok):
        return None
    return PlanModule(
        line,
        grade,
        course,
        class_code,
        texts[3],
        texts[4],
        texts[5],
        minutes,  # type: ignore[arg-type]
        teacher.process_number if teacher else None,
        teacher.name if teacher else None,
        teacher.active if teacher else True,
    )


def _parse_modules(
    rows: Sequence[Sequence[object]], teachers: Sequence[PlanTeacher], issues: _Issues
) -> list[PlanModule]:
    by_name = _teachers_by_name(teachers)
    modules: list[PlanModule] = []
    seen: dict[tuple[str, str, str], int] = {}
    for line, row in enumerate(rows[1:], start=2):
        if _is_blank(row):
            continue
        module = _parse_module(row, line, by_name, issues)
        if module is None:
            continue
        identity = (module.class_code, _key(module.subject), _key(module.code))
        if identity in seen:
            issues.error(
                "module_repeated",
                line,
                4,
                f"Módulo repetido nesta turma e disciplina (linha {seen[identity]}).",
            )
            continue
        seen[identity] = line
        modules.append(module)
    return modules


def _parse_abbreviations(
    rows: Sequence[Sequence[object]], modules: Sequence[PlanModule], issues: _Issues
) -> list[SubjectAbbreviation]:
    """Keep only the subjects that the matrix uses; the sheet has thousands of others."""
    used = {_key(module.subject) for module in modules}
    kept: dict[str, SubjectAbbreviation] = {}
    for line, row in enumerate(rows[1:], start=2):
        subject, abbreviation = _text(_cell(row, 1)), _text(_cell(row, 2))
        if _key(subject) not in used or not abbreviation:
            continue
        if _too_long(issues, abbreviation, MAX_ABBREVIATION, line, 2):
            continue
        first = kept.setdefault(_key(subject), SubjectAbbreviation(line, subject, abbreviation))
        if first.abbreviation != abbreviation:
            issues.warning(
                "abbreviation_conflict",
                line,
                2,
                f"A disciplina já tem a abreviatura '{first.abbreviation}' (linha {first.row}); fica esta.",
            )
    return list(kept.values())


def _check_annual_load(
    teachers: Sequence[PlanTeacher], modules: Sequence[PlanModule], issues: _Issues
) -> None:
    given: dict[str, int] = defaultdict(int)
    for module in modules:
        if module.teacher_process:
            given[module.teacher_process] += module.minutes
    for teacher in teachers:
        if (
            teacher.annual_minutes is not None
            and teacher.annual_minutes != given[teacher.process_number]
        ):
            issues.warning(
                "annual_load_differs",
                teacher.row,
                5,
                f"Carga anual {teacher.annual_minutes / 60:g} h, mas a soma das horas da matriz é "
                f"{given[teacher.process_number] / 60:g} h.",
            )


def parse_school_plan(sheets: Sheets) -> SchoolPlanParse:
    named = _sheet_by_name(sheets)
    if len(named) < len(HEADERS):
        return SchoolPlanParse(False, None, ())
    issues = {name: _Issues(name) for name in HEADERS}
    for name, rows in named.items():
        _check_headers(name, rows, issues[name])
    all_issues = lambda: tuple(item for name in HEADERS for item in issues[name].items)  # noqa: E731
    if any(issues[name].items for name in HEADERS):
        return SchoolPlanParse(True, SchoolPlan((), (), ()), all_issues())
    teachers = _parse_teachers(named[DSD], issues[DSD])
    modules = _parse_modules(named[MATRIX], teachers, issues[MATRIX])
    abbreviations = _parse_abbreviations(named[ABBREVIATIONS], modules, issues[ABBREVIATIONS])
    _check_annual_load(teachers, modules, issues[DSD])
    return SchoolPlanParse(
        True, SchoolPlan(tuple(teachers), tuple(modules), tuple(abbreviations)), all_issues()
    )
