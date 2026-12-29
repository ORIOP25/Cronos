"""Pure rules for the school plan workbook: recognise it, validate it, parse it.

Input is the plain rows of ``workbook_reader`` (row ``n`` of a sheet is ``rows[n - 1]``). There is
no database here. Issues use the sheet name as resource, the Excel row as line and the cell
reference as field.
"""

from __future__ import annotations

import datetime
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from app.core.text import fold_text
from app.services.bulk_import_policy import BulkImportIssue
from app.services.workbook_reader import CellError, sheet_key

DSD = "DSD"
MATRIX = "Matrizes"
ABBREVIATIONS = "Abreviaturas"

# DSD role columns, matched by case/accent-folded header. The column position is not fixed.
ROLE_HEADER_CODES: dict[str, str] = {
    "dt": "DT",
    "direcao de turma": "DT",
    "dc": "DC",
    "direcao de curso": "DC",
    "outros": "OUTROS",
}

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
MAX_HOURS = 10_000
# Database column sizes.
MAX_CLASS_CODE = 50  # the class external code column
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
class PlanRole:
    code: str
    minutes: int


@dataclass(frozen=True)
class PlanTeacher:
    row: int
    process_number: str
    name: str
    annual_minutes: int | None
    active: bool
    roles: tuple[PlanRole, ...] = ()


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
    role_codes: tuple[str, ...] = ()


@dataclass(frozen=True)
class SchoolPlanParse:
    recognised: bool
    plan: SchoolPlan | None
    issues: tuple[BulkImportIssue, ...]


Sheets = Mapping[str, Sequence[Sequence[object]]]


def _key(value: object) -> str:
    return sheet_key(_text(value))


def _text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _is_plain_text(value: object) -> bool:
    """Text, a whole number or nothing. A date, a boolean or a fraction was not typed as text."""
    if isinstance(value, bool | datetime.date | datetime.time | datetime.timedelta):
        return False
    return not (isinstance(value, float) and not value.is_integer())


def _plain_text_cells(
    row: Sequence[object], line: int, columns: Sequence[int], issues: _Issues
) -> bool:
    ok = True
    for column in columns:
        if not _is_plain_text(_cell(row, column)):
            issues.error(
                "text_cell_invalid",
                line,
                column,
                "Esta célula tem de ser texto, não data ou número.",
            )
            ok = False
    return ok


def _cell(row: Sequence[object], column: int) -> object:
    return row[column] if column < len(row) else None


def _ref(column: int, line: int) -> str:
    letters = ""
    number = column + 1
    while number:
        number, remainder = divmod(number - 1, 26)
        letters = chr(ord("A") + remainder) + letters
    return f"{letters}{line}"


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
        if not hours.is_finite() or hours < 0 or hours > MAX_HOURS or hours * 2 != hours * 2 // 1:
            return None
    except InvalidOperation:
        return None
    return int(hours * 60)


def _grade(value: object) -> int | None:
    try:
        grade = Decimal(_text(value))
        return next((g for g in range(MIN_GRADE, MAX_GRADE + 1) if grade == g), None)
    except InvalidOperation:
        return None


def _too_long(issues: _Issues, text: str, limit: int, line: int, column: int) -> bool:
    if len(text) <= limit:
        return False
    issues.error("text_too_long", line, column, f"Texto com mais de {limit} caracteres.")
    return True


def _role_columns(rows: Sequence[Sequence[object]], issues: _Issues) -> dict[str, int]:
    """Role code -> DSD column index, matched by header and independent of column order."""
    found: dict[str, int] = {}
    first = rows[0] if rows else ()
    for column, value in enumerate(first):
        code = ROLE_HEADER_CODES.get(fold_text(_text(value)))
        if code is None:
            continue
        if code in found:
            issues.error(
                "role_header_repeated",
                1,
                column,
                f"A coluna de cargo {code} está repetida.",
            )
            continue
        found[code] = column
    return found


def _role_minutes(value: object) -> tuple[int | None, str | None]:
    """Positive annual role hours as minutes; blank or zero is ignored, other values are errors."""
    text = _text(value)
    if not text:
        return None, None
    try:
        hours = Decimal(text.replace(",", "."))
        if not hours.is_finite() or hours < 0 or hours > MAX_HOURS:
            return None, "invalid"
        if hours == 0:
            return None, None
        minutes = round(hours * 60)
    except InvalidOperation:
        return None, "invalid"
    if minutes <= 0:
        return None, "invalid"
    return int(minutes), None


def _parse_roles(
    row: Sequence[object],
    line: int,
    role_columns: Mapping[str, int],
    issues: _Issues,
) -> tuple[PlanRole, ...]:
    roles: list[PlanRole] = []
    for code, column in role_columns.items():
        minutes, problem = _role_minutes(_cell(row, column))
        if problem is not None:
            issues.error(
                "role_hours_invalid",
                line,
                column,
                "As horas de cargo têm de ser um número positivo.",
            )
            continue
        if minutes is not None:
            roles.append(PlanRole(code, minutes))
    return tuple(roles)


def _parse_teachers(
    rows: Sequence[Sequence[object]],
    role_columns: Mapping[str, int],
    issues: _Issues,
) -> tuple[list[PlanTeacher], set[str]]:
    """The teachers, and the names of the rows that were refused (their modules stay quiet)."""
    teachers: list[PlanTeacher] = []
    refused: set[str] = set()
    seen: dict[str, int] = {}
    for line, row in enumerate(rows[1:], start=2):
        if _is_blank(row):
            continue
        process, name = _text(_cell(row, 0)), _text(_cell(row, 1))
        ok = _plain_text_cells(row, line, (0, 1), issues)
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
        raw_load = _text(_cell(row, 5))
        load = _minutes(raw_load) if raw_load else None
        if raw_load and load is None:
            issues.warning(
                "annual_load_invalid", line, 5, "Carga anual inválida: só serve de verificação."
            )
        if ok:
            roles = _parse_roles(row, line, role_columns, issues)
            teachers.append(
                PlanTeacher(line, process, name, load, _key(_cell(row, 21)) == _ACTIVE, roles)
            )
        elif name:
            refused.add(_key(name))
    return teachers, refused


@dataclass(frozen=True)
class _Teachers:
    by_name: dict[str, list[PlanTeacher]]
    refused: set[str]


def _teachers_by_name(teachers: Sequence[PlanTeacher], refused: set[str]) -> _Teachers:
    by_name: dict[str, list[PlanTeacher]] = defaultdict(list)
    for teacher in teachers:
        by_name[_key(teacher.name)].append(teacher)
    return _Teachers(by_name, refused)


def _resolve_teacher(
    row: Sequence[object], line: int, teachers: _Teachers, issues: _Issues
) -> tuple[bool, PlanTeacher | None]:
    """(row is usable, teacher). A blank or inactive teacher is only a warning."""
    name = _text(_cell(row, 7))
    if not name:
        issues.warning("module_without_teacher", line, 7, "Módulo sem docente: fica sem docente.")
        return True, None
    candidates = teachers.by_name.get(_key(name), [])
    if not candidates and _key(name) in teachers.refused:
        return False, None  # the DSD row already has its error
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
    row: Sequence[object], line: int, teachers: _Teachers, issues: _Issues
) -> PlanModule | None:
    ok = _plain_text_cells(row, line, (2, 3, 4, 5), issues)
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
    if texts[4] and not texts[5]:
        issues.warning(
            "module_name_blank", line, 5, "Módulo sem nome: fica o código do módulo como nome."
        )
        texts[5] = texts[4]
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
    teacher_ok, teacher = _resolve_teacher(row, line, teachers, issues)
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
    rows: Sequence[Sequence[object]],
    teachers: _Teachers,
    issues: _Issues,
) -> list[PlanModule]:
    modules: list[PlanModule] = []
    seen: dict[tuple[str, str, str], int] = {}
    for line, row in enumerate(rows[1:], start=2):
        if _is_blank(row):
            continue
        module = _parse_module(row, line, teachers, issues)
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


def _error_message(error: CellError, line: int, column: int) -> str:
    return f"A célula {_ref(column, line)} tem um erro do Excel ({error.text})."


def _error_cells(rows: Sequence[Sequence[object]], columns: Sequence[int], issues: _Issues) -> None:
    for line, row in enumerate(rows[1:], start=2):
        for column in columns:
            value = _cell(row, column)
            if isinstance(value, CellError):
                issues.error("error_cell", line, column, _error_message(value, line, column))


def _parse_abbreviations(
    rows: Sequence[Sequence[object]], modules: Sequence[PlanModule], issues: _Issues
) -> list[SubjectAbbreviation]:
    """Keep only the subjects that the matrix uses; the sheet has thousands of others."""
    used = {_key(module.subject) for module in modules}
    kept: dict[str, SubjectAbbreviation] = {}
    for line, row in enumerate(rows[1:], start=2):
        if isinstance(_cell(row, 1), CellError):
            issues.error("error_cell", line, 1, _error_message(_cell(row, 1), line, 1))
            continue
        subject, abbreviation = _text(_cell(row, 1)), _text(_cell(row, 2))
        if _key(subject) not in used:
            continue
        if isinstance(_cell(row, 2), CellError):
            issues.error("error_cell", line, 2, _error_message(_cell(row, 2), line, 2))
            continue
        if not _plain_text_cells(row, line, (1, 2), issues) or not abbreviation:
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
    role_columns = _role_columns(named[DSD], issues[DSD])
    all_issues = lambda: tuple(item for name in HEADERS for item in issues[name].items)  # noqa: E731
    for name in (DSD, MATRIX):
        columns = tuple(HEADERS[name]) + (tuple(role_columns.values()) if name == DSD else ())
        _error_cells(named[name], columns, issues[name])
    if any(issues[name].items for name in HEADERS):
        return SchoolPlanParse(True, SchoolPlan((), (), ()), all_issues())
    teachers, refused = _parse_teachers(named[DSD], role_columns, issues[DSD])
    modules = _parse_modules(named[MATRIX], _teachers_by_name(teachers, refused), issues[MATRIX])
    abbreviations = _parse_abbreviations(named[ABBREVIATIONS], modules, issues[ABBREVIATIONS])
    _check_annual_load(teachers, modules, issues[DSD])
    return SchoolPlanParse(
        True,
        SchoolPlan(
            tuple(teachers),
            tuple(modules),
            tuple(abbreviations),
            tuple(role_columns),
        ),
        all_issues(),
    )
