"""Pure rules for the school availability proposals workbook.

The workbook has a ``PROPOSTAS`` sheet with a ``key`` and ``json`` header row and one
proposal per row in the second column. The rules parse the JSON, validate it against
the school's teachers and grids, select one proposal per teacher and expand its marks.
There is no database or FastAPI code here.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time

from app.core.text import fold_text
from app.scheduler.domain.availability_marks import (
    ADDITIONAL_SCORE,
    LESSONS_SCORE,
    ROLES_SCORE,
)
from app.services.bulk_import_policy import BulkImportIssue

PROPOSALS_SHEET = "PROPOSTAS"
RESOURCE = PROPOSALS_SHEET
KIND = "availability_proposals"
HEADERS = ("key", "json")
MODE_WEEKLY = "weekly"
MODE_TOTAL = "total"
_MODE_VALUES = frozenset({MODE_WEEKLY, MODE_TOTAL})
MARK_SCORES = {"main": LESSONS_SCORE, "extra": ADDITIONAL_SCORE, "roles": ROLES_SCORE}
_WEEK_ERROR = (
    "Só é possível importar propostas de uma semana. "
    "Preencha a alternância de duas semanas na grelha do professor."
)
_FIELD_REQUIRED = "Campo obrigatório."
_BUILDING_UNKNOWN = "Edifício não encontrado. Escreva o código de um edifício da escola."


@dataclass(frozen=True)
class GridBlock:
    timeslot_id: int
    day_of_week: int


@dataclass(frozen=True)
class GridBuilding:
    id: int
    code: str
    has_own_grid: bool
    # Blocks of the building's effective grid ordered by weekday and start time; a
    # building without its own grid resolves the first building's grid.
    blocks: tuple[GridBlock, ...]


@dataclass(frozen=True)
class TeacherInfo:
    id: int
    name: str


@dataclass(frozen=True)
class SchoolContext:
    teachers_by_process: Mapping[str, TeacherInfo]
    buildings: tuple[GridBuilding, ...]


@dataclass(frozen=True)
class _Cell:
    index: int
    day: int
    building_code: str
    position: int
    mark: str
    score: int


@dataclass(frozen=True)
class _FullDay:
    index: int
    day: int
    site: str | None


@dataclass(frozen=True)
class _Lunch:
    index: int
    day: int
    site: str
    start_minutes: int


@dataclass(frozen=True)
class ParsedProposal:
    """One readable proposal row. Inactive rows have no parsed payload."""

    line: int
    proposal_id: str
    teacher_process: str
    at: datetime
    active: bool
    mode: str | None = None
    cells: tuple[_Cell, ...] = ()
    full_days: tuple[_FullDay, ...] = ()
    lunches: tuple[_Lunch, ...] = ()


@dataclass(frozen=True)
class ProposalParse:
    proposals: tuple[ParsedProposal, ...] = ()
    issues: tuple[BulkImportIssue, ...] = ()


@dataclass(frozen=True)
class _ResolvedCell:
    timeslot_id: int
    score: int


@dataclass(frozen=True)
class _ResolvedLunch:
    day: int
    start_minutes: int


@dataclass(frozen=True)
class _ValidProposal:
    parsed: ParsedProposal
    teacher: TeacherInfo
    cells: tuple[_ResolvedCell, ...]
    full_day_timeslot_ids: frozenset[int]
    lunches: tuple[_ResolvedLunch, ...]


@dataclass(frozen=True)
class ProposalQuestionOption:
    proposal_id: str
    lessons: int
    extras: int
    roles: int
    total_mode: bool
    full_days: int


@dataclass(frozen=True)
class ProposalQuestion:
    teacher_id: str
    teacher_name: str
    options: tuple[ProposalQuestionOption, ...]


@dataclass(frozen=True)
class TeacherSelection:
    """The chosen proposal of one teacher, expanded into stored rows (week 1)."""

    teacher_id: int
    teacher_process: str
    proposal_id: str
    marks: tuple[tuple[int, int], ...]
    lunches: tuple[tuple[int, time], ...]


@dataclass(frozen=True)
class StoredAvailability:
    submitted: bool
    alternation_start: date | None
    marks: tuple[tuple[int, int, int], ...] = ()
    lunches: tuple[tuple[int, int, time], ...] = ()

    @property
    def has_any(self) -> bool:
        return (
            self.submitted
            or self.alternation_start is not None
            or bool(self.marks)
            or bool(self.lunches)
        )


@dataclass(frozen=True)
class ProposalAnalysis:
    can_commit: bool
    counts: dict[str, int] = field(default_factory=dict)
    questions: tuple[ProposalQuestion, ...] = ()
    issues: tuple[BulkImportIssue, ...] = ()
    selected: tuple[TeacherSelection, ...] = ()
    valid_teacher_processes: tuple[str, ...] = ()


def _issue(
    issues: list[BulkImportIssue],
    code: str,
    message: str,
    line: int | None,
    field: str | None,
    *,
    severity: str = "error",
) -> None:
    issues.append(BulkImportIssue(code, severity, RESOURCE, line, field, message))  # type: ignore[arg-type]


def _missing(issues: list[BulkImportIssue], line: int, path: str) -> None:
    _issue(issues, "field_required", _FIELD_REQUIRED, line, path)


def _text(
    obj: Mapping, key: str, path: str, line: int, issues: list[BulkImportIssue]
) -> str | None:
    value = obj.get(key)
    if value is None:
        _missing(issues, line, path)
        return None
    if not isinstance(value, str):
        _issue(issues, "field_invalid", "Indique um texto.", line, path)
        return None
    text = value.strip()
    if not text:
        _issue(issues, "field_invalid", "Indique um texto.", line, path)
        return None
    return text


def _identifier(
    obj: Mapping, key: str, path: str, line: int, issues: list[BulkImportIssue]
) -> str | None:
    """Text or whole number identifier, stored as trimmed text."""
    value = obj.get(key)
    if value is None:
        _missing(issues, line, path)
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        _issue(issues, "field_invalid", "Indique um identificador.", line, path)
        return None
    text = str(value).strip()
    if not text:
        _issue(issues, "field_invalid", "Indique um identificador.", line, path)
        return None
    return text


def _integer(
    obj: Mapping, key: str, path: str, line: int, issues: list[BulkImportIssue]
) -> int | None:
    value = obj.get(key)
    if value is None:
        _missing(issues, line, path)
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        _issue(issues, "field_invalid", "Indique um número inteiro.", line, path)
        return None
    return value


def _boolean(
    obj: Mapping, key: str, path: str, line: int, issues: list[BulkImportIssue]
) -> bool | None:
    value = obj.get(key)
    if value is None:
        _missing(issues, line, path)
        return None
    if not isinstance(value, bool):
        _issue(issues, "field_invalid", "Indique verdadeiro ou falso.", line, path)
        return None
    return value


def _datetime(
    obj: Mapping, key: str, path: str, line: int, issues: list[BulkImportIssue]
) -> datetime | None:
    value = obj.get(key)
    if value is None:
        _missing(issues, line, path)
        return None
    if not isinstance(value, str) or not value.strip():
        _issue(issues, "at_invalid", "Indique uma data e hora ISO 8601.", line, path)
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        _issue(issues, "at_invalid", "Indique uma data e hora ISO 8601.", line, path)
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        _issue(
            issues,
            "at_naive",
            "A data e hora da proposta tem de indicar o fuso horário (por exemplo, +01:00 ou Z).",
            line,
            path,
        )
        return None
    return parsed


def _week(obj: Mapping, path: str, line: int, issues: list[BulkImportIssue]) -> int | None:
    week = _integer(obj, "week", path, line, issues)
    if week is not None and week != 0:
        _issue(issues, "week_unsupported", _WEEK_ERROR, line, path)
        return None
    return week


def _day(obj: Mapping, path: str, line: int, issues: list[BulkImportIssue]) -> int | None:
    day = _integer(obj, "day", path, line, issues)
    if day is not None and not 0 <= day <= 6:
        _issue(
            issues,
            "day_invalid",
            "Indique um dia entre 0 (segunda) e 6 (domingo).",
            line,
            path,
        )
        return None
    return day


def _list(
    payload: Mapping, key: str, path: str, line: int, issues: list[BulkImportIssue]
) -> list | None:
    value = payload.get(key)
    if value is None:
        _missing(issues, line, path)
        return None
    if not isinstance(value, list):
        _issue(issues, "field_invalid", "Indique uma lista.", line, path)
        return None
    return value


def _parse_cells(payload: Mapping, line: int, issues: list[BulkImportIssue]) -> tuple[_Cell, ...]:
    items = _list(payload, "cells", "payload.cells", line, issues)
    if items is None:
        return ()
    cells: list[_Cell] = []
    for index, item in enumerate(items):
        base = f"payload.cells[{index}]"
        if not isinstance(item, dict):
            _issue(issues, "field_invalid", "Cada célula tem de ser um objeto.", line, base)
            continue
        day = _day(item, f"{base}.day", line, issues)
        raw_slot = _text(item, "slot", f"{base}.slot", line, issues)
        building_code = position = None
        if raw_slot is not None:
            code, separator, raw_position = raw_slot.rpartition("-")
            if separator and code.strip() and raw_position.isascii() and raw_position.isdecimal():
                try:
                    position = int(raw_position)
                except ValueError:
                    position = None
            if position is None:
                _issue(
                    issues,
                    "slot_invalid",
                    "Use o formato CÓDIGO-POSIÇÃO, por exemplo E1-0.",
                    line,
                    f"{base}.slot",
                )
            else:
                building_code = code.strip()
        kind = _text(item, "kind", f"{base}.kind", line, issues)
        if kind is not None and kind not in MARK_SCORES:
            _issue(
                issues,
                "kind_invalid",
                "Marca desconhecida. Use main (Aulas), extra (Adicionais) ou roles (Cargos).",
                line,
                f"{base}.kind",
            )
            kind = None
        week = _week(item, f"{base}.week", line, issues)
        if None not in (day, building_code, position, kind, week):
            cells.append(
                _Cell(
                    index=index,
                    day=day,  # type: ignore[arg-type]
                    building_code=building_code,  # type: ignore[arg-type]
                    position=position,  # type: ignore[arg-type]
                    mark=kind,  # type: ignore[arg-type]
                    score=MARK_SCORES[kind],  # type: ignore[index]
                )
            )
    return tuple(cells)


def _parse_full_days(
    payload: Mapping, line: int, issues: list[BulkImportIssue]
) -> tuple[_FullDay, ...]:
    items = _list(payload, "fullDays", "payload.fullDays", line, issues)
    if items is None:
        return ()
    full_days: list[_FullDay] = []
    for index, item in enumerate(items):
        base = f"payload.fullDays[{index}]"
        if not isinstance(item, dict):
            _issue(issues, "field_invalid", "Cada dia completo tem de ser um objeto.", line, base)
            continue
        day = _day(item, f"{base}.day", line, issues)
        site: str | None = None
        if item.get("site") is not None:
            site = _text(item, "site", f"{base}.site", line, issues)
        week = _week(item, f"{base}.week", line, issues)
        if None not in (day, week):
            full_days.append(_FullDay(index=index, day=day, site=site))  # type: ignore[arg-type]
    return tuple(full_days)


def _parse_lunches(
    payload: Mapping, line: int, issues: list[BulkImportIssue]
) -> tuple[_Lunch, ...]:
    items = _list(payload, "lunches", "payload.lunches", line, issues)
    if items is None:
        return ()
    lunches: list[_Lunch] = []
    for index, item in enumerate(items):
        base = f"payload.lunches[{index}]"
        if not isinstance(item, dict):
            _issue(issues, "field_invalid", "Cada almoço tem de ser um objeto.", line, base)
            continue
        day = _day(item, f"{base}.day", line, issues)
        site = _text(item, "site", f"{base}.site", line, issues)
        start = _integer(item, "start", f"{base}.start", line, issues)
        if start is not None and not 0 <= start < 24 * 60:
            _issue(
                issues,
                "lunch_start_invalid",
                "Indique os minutos após a meia-noite entre 0 e 1439.",
                line,
                f"{base}.start",
            )
            start = None
        week = _week(item, f"{base}.week", line, issues)
        if None not in (day, site, start, week):
            lunches.append(
                _Lunch(
                    index=index,
                    day=day,  # type: ignore[arg-type]
                    site=site,  # type: ignore[arg-type]
                    start_minutes=start,  # type: ignore[arg-type]
                )
            )
    return tuple(lunches)


def _parse_proposal_row(
    row: Sequence[object], line: int, issues: list[BulkImportIssue]
) -> ParsedProposal | None:
    raw = row[1] if len(row) > 1 else None
    if not isinstance(raw, str) or not raw.strip():
        _issue(
            issues,
            "json_invalid",
            "A célula da proposta tem de conter texto JSON.",
            line,
            f"B{line}",
        )
        return None
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, ValueError, TypeError, RecursionError):
        _issue(
            issues,
            "json_invalid",
            "Não foi possível ler o JSON desta proposta.",
            line,
            f"B{line}",
        )
        return None
    if not isinstance(data, dict):
        _issue(
            issues,
            "json_invalid",
            "A proposta tem de ser um objeto JSON.",
            line,
            f"B{line}",
        )
        return None

    before = len(issues)
    key = _identifier(data, "key", "key", line, issues)
    proposal_id = _identifier(data, "id", "id", line, issues)
    teacher_process = _identifier(data, "teacherId", "teacherId", line, issues)
    at = _datetime(data, "at", "at", line, issues)
    status = _text(data, "status", "status", line, issues)
    counts = data.get("counts")
    met = None
    if counts is None:
        _missing(issues, line, "counts")
    elif not isinstance(counts, dict):
        _issue(issues, "field_invalid", "Indique um objeto.", line, "counts")
    else:
        met = _boolean(counts, "met", "counts.met", line, issues)
    if len(issues) != before or None in (key, proposal_id, teacher_process, at, status, met):
        return None
    active = status == "submitted" and met is True
    if not active:
        return ParsedProposal(
            line=line,
            proposal_id=proposal_id,  # type: ignore[arg-type]
            teacher_process=teacher_process,  # type: ignore[arg-type]
            at=at,  # type: ignore[arg-type]
            active=False,
        )

    before = len(issues)
    payload = data.get("payload")
    if payload is None:
        _missing(issues, line, "payload")
        return None
    if not isinstance(payload, dict):
        _issue(issues, "field_invalid", "Indique um objeto.", line, "payload")
        return None
    mode = _text(payload, "mode", "payload.mode", line, issues)
    if mode is not None and mode not in _MODE_VALUES:
        _issue(
            issues,
            "mode_invalid",
            "Modo desconhecido. Use weekly ou total.",
            line,
            "payload.mode",
        )
        mode = None
    cells = _parse_cells(payload, line, issues)
    full_days = _parse_full_days(payload, line, issues)
    lunches = _parse_lunches(payload, line, issues)
    if payload.get("notes") is not None and not isinstance(payload["notes"], str):
        _issue(issues, "field_invalid", "As notas têm de ser texto.", line, "payload.notes")
    if len(issues) != before or mode is None:
        return None
    return ParsedProposal(
        line=line,
        proposal_id=proposal_id,  # type: ignore[arg-type]
        teacher_process=teacher_process,  # type: ignore[arg-type]
        at=at,  # type: ignore[arg-type]
        active=True,
        mode=mode,
        cells=cells,
        full_days=full_days,
        lunches=lunches,
    )


def _is_blank(row: Sequence[object]) -> bool:
    return not any(value is not None and str(value).strip() != "" for value in row)


def parse_proposal_sheet(
    rows: Sequence[Sequence[object]] | None,
) -> ProposalParse:
    """Parse the PROPOSTAS sheet rows (row 1 is the header)."""
    issues: list[BulkImportIssue] = []
    if rows is None:
        _issue(
            issues,
            "sheet_missing",
            "O ficheiro não tem a folha PROPOSTAS.",
            None,
            None,
        )
        return ProposalParse(issues=tuple(issues))
    header = rows[0] if rows else ()
    first = str(header[0]).strip().casefold() if len(header) > 0 and header[0] is not None else ""
    second = str(header[1]).strip().casefold() if len(header) > 1 and header[1] is not None else ""
    if (first, second) != HEADERS:
        _issue(
            issues,
            "header_invalid",
            "A folha PROPOSTAS tem de começar com as colunas key e json.",
            1,
            "A1",
        )
        return ProposalParse(issues=tuple(issues))
    proposals: list[ParsedProposal] = []
    for line, row in enumerate(rows[1:], start=2):
        if _is_blank(row):
            continue
        parsed = _parse_proposal_row(row, line, issues)
        if parsed is not None:
            proposals.append(parsed)
    return ProposalParse(tuple(proposals), tuple(issues))


def _building_by_code(buildings: Sequence[GridBuilding], code: str) -> GridBuilding | None:
    folded = fold_text(code)
    for building in buildings:
        if fold_text(building.code) == folded:
            return building
    return None


def _kind_counts(cells: Sequence[_Cell]) -> tuple[int, int, int]:
    lessons = sum(1 for cell in cells if cell.mark == "main")
    extras = sum(1 for cell in cells if cell.mark == "extra")
    roles = sum(1 for cell in cells if cell.mark == "roles")
    return lessons, extras, roles


def _full_day_blocks(
    day: int,
    site: GridBuilding | None,
    cell_building_ids: Collection[int],
    school: SchoolContext,
) -> list[GridBlock]:
    """Blocks of ``day`` in the site, else the cell buildings, else every grid."""
    if site is not None:
        targets = [site]
    elif cell_building_ids:
        targets = [building for building in school.buildings if building.id in cell_building_ids]
    else:
        targets = [building for building in school.buildings if building.has_own_grid]
    return [block for building in targets for block in building.blocks if block.day_of_week == day]


def _no_blocks(issues: list[BulkImportIssue], line: int, path: str) -> None:
    _issue(
        issues,
        "full_day_without_blocks",
        "Não há blocos na grelha para marcar este dia completo ou a disponibilidade total.",
        line,
        path,
    )


def _resolve_proposal(
    parsed: ParsedProposal,
    school: SchoolContext,
    issues: list[BulkImportIssue],
) -> _ValidProposal | None:
    teacher = school.teachers_by_process.get(parsed.teacher_process)
    if teacher is None:
        _issue(
            issues,
            "teacher_unknown",
            "Não existe nenhum professor com este número de processo.",
            parsed.line,
            "teacherId",
        )
        return None
    before = len(issues)
    cells: list[_ResolvedCell] = []
    cell_by_timeslot: dict[int, _ResolvedCell] = {}
    cell_buildings: set[int] = set()
    for cell in parsed.cells:
        path = f"payload.cells[{cell.index}]"
        building = _building_by_code(school.buildings, cell.building_code)
        if building is None:
            _issue(
                issues,
                "building_unknown",
                _BUILDING_UNKNOWN,
                parsed.line,
                f"{path}.slot",
            )
            continue
        # A position counts only the blocks of the cell's own weekday.
        day_blocks = [block for block in building.blocks if block.day_of_week == cell.day]
        if cell.position >= len(day_blocks):
            _issue(
                issues,
                "slot_position_out_of_range",
                f"A posição {cell.position} não existe na grelha do edifício {building.code}.",
                parsed.line,
                f"{path}.slot",
            )
            continue
        block = day_blocks[cell.position]
        previous = cell_by_timeslot.get(block.timeslot_id)
        if previous is not None:
            if previous.score != cell.score:
                _issue(
                    issues,
                    "cell_conflict",
                    "Este bloco aparece mais do que uma vez com marcas diferentes.",
                    parsed.line,
                    f"{path}.kind",
                )
            continue
        resolved = _ResolvedCell(timeslot_id=block.timeslot_id, score=cell.score)
        cell_by_timeslot[block.timeslot_id] = resolved
        cells.append(resolved)
        cell_buildings.add(building.id)

    full_day_timeslot_ids: set[int] = set()
    for item in parsed.full_days:
        path = f"payload.fullDays[{item.index}]"
        site_building = None
        if item.site is not None:
            site_building = _building_by_code(school.buildings, item.site)
            if site_building is None:
                _issue(
                    issues,
                    "building_unknown",
                    _BUILDING_UNKNOWN,
                    parsed.line,
                    f"{path}.site",
                )
                continue
        if parsed.mode == MODE_TOTAL:
            continue
        blocks = _full_day_blocks(item.day, site_building, cell_buildings, school)
        if not blocks:
            _no_blocks(issues, parsed.line, f"{path}.day")
        full_day_timeslot_ids.update(block.timeslot_id for block in blocks)

    if parsed.mode == MODE_TOTAL and not any(building.blocks for building in school.buildings):
        _no_blocks(issues, parsed.line, "payload.mode")

    lunches: list[_ResolvedLunch] = []
    lunch_by_day: dict[int, _ResolvedLunch] = {}
    for item in parsed.lunches:
        path = f"payload.lunches[{item.index}]"
        site_building = _building_by_code(school.buildings, item.site)
        if site_building is None:
            _issue(
                issues,
                "building_unknown",
                _BUILDING_UNKNOWN,
                parsed.line,
                f"{path}.site",
            )
            continue
        previous_lunch = lunch_by_day.get(item.day)
        if previous_lunch is not None:
            if previous_lunch.start_minutes != item.start_minutes:
                _issue(
                    issues,
                    "lunch_conflict",
                    "Há duas horas de almoço diferentes neste dia.",
                    parsed.line,
                    f"{path}.start",
                )
            continue
        resolved_lunch = _ResolvedLunch(item.day, item.start_minutes)
        lunch_by_day[item.day] = resolved_lunch
        lunches.append(resolved_lunch)

    if len(issues) != before:
        return None
    return _ValidProposal(
        parsed=parsed,
        teacher=teacher,
        cells=tuple(cells),
        full_day_timeslot_ids=frozenset(full_day_timeslot_ids),
        lunches=tuple(lunches),
    )


def _expand_marks(
    proposal: _ValidProposal, school: SchoolContext
) -> tuple[tuple[tuple[int, int], ...], tuple[tuple[int, time], ...]]:
    marks: dict[int, int] = {}
    if proposal.parsed.mode == MODE_TOTAL:
        for building in school.buildings:
            for block in building.blocks:
                marks[block.timeslot_id] = LESSONS_SCORE
    else:
        marks = dict.fromkeys(proposal.full_day_timeslot_ids, LESSONS_SCORE)
        # An explicit cell of the same timeslot wins over the full day.
        for cell in proposal.cells:
            marks[cell.timeslot_id] = cell.score
    lunches = tuple(
        sorted(
            (item.day, time(item.start_minutes // 60, item.start_minutes % 60))
            for item in proposal.lunches
        )
    )
    return tuple(sorted(marks.items())), lunches


def _answer_map(
    answers: Sequence[tuple[str, str]], issues: list[BulkImportIssue]
) -> dict[str, str]:
    by_teacher: dict[str, str] = {}
    for raw_teacher, raw_proposal in answers:
        teacher_id = str(raw_teacher).strip()
        proposal_id = str(raw_proposal).strip()
        previous = by_teacher.get(teacher_id)
        if previous is not None and previous != proposal_id:
            _issue(
                issues,
                "answer_conflict",
                "Escolha só uma proposta para cada professor.",
                None,
                "answers",
            )
            continue
        by_teacher[teacher_id] = proposal_id
    return by_teacher


def _invalid_answer(issues: list[BulkImportIssue]) -> None:
    _issue(
        issues,
        "answer_invalid",
        "A proposta escolhida não é uma das opções deste professor.",
        None,
        "answers",
    )


def analyse_proposals(
    parsed: ProposalParse,
    school: SchoolContext,
    answers: Sequence[tuple[str, str]] = (),
) -> ProposalAnalysis:
    """Validate against the school, select one proposal per teacher and expand marks."""
    issues: list[BulkImportIssue] = list(parsed.issues)
    counts = {
        "proposals": 0,
        "teachers": 0,
        "lessons": 0,
        "extras": 0,
        "roles": 0,
        "full_days": 0,
        "total_mode": 0,
    }
    named_known: dict[str, int] = {}
    for proposal in parsed.proposals:
        if proposal.teacher_process in school.teachers_by_process:
            named_known.setdefault(proposal.teacher_process, proposal.line)

    valid_by_teacher: dict[str, list[_ValidProposal]] = defaultdict(list)
    failed: set[str] = set()
    first_rows: dict[tuple[str, str, datetime], ParsedProposal] = {}
    for proposal in parsed.proposals:
        if not proposal.active:
            continue
        # One proposal id at one instant is one proposal, whatever rows repeat it.
        first = first_rows.setdefault(
            (proposal.teacher_process, proposal.proposal_id, proposal.at), proposal
        )
        if first is not proposal:
            if replace(proposal, line=first.line) != first:
                _issue(
                    issues,
                    "proposal_id_repeated",
                    "A mesma proposta aparece noutra linha com um conteúdo diferente.",
                    proposal.line,
                    "id",
                )
            continue
        valid = _resolve_proposal(proposal, school, issues)
        if valid is None:
            failed.add(proposal.teacher_process)
            continue
        valid_by_teacher[proposal.teacher_process].append(valid)
        lessons, extras, roles = _kind_counts([cell for cell in proposal.cells])
        counts["proposals"] += 1
        counts["lessons"] += lessons
        counts["extras"] += extras
        counts["roles"] += roles
        counts["full_days"] += len(proposal.full_days)
        counts["total_mode"] += int(proposal.mode == MODE_TOTAL)
    counts["teachers"] = len(valid_by_teacher)
    for process, line in named_known.items():
        if process not in valid_by_teacher and process not in failed:
            teacher = school.teachers_by_process[process]
            _issue(
                issues,
                "no_valid_proposal",
                f"O professor {teacher.name} não tem nenhuma proposta válida.",
                line,
                None,
                severity="warning",
            )

    answer_by_teacher = _answer_map(answers, issues)
    questions: list[ProposalQuestion] = []
    selected: list[TeacherSelection] = []
    for process, proposals in valid_by_teacher.items():
        teacher = proposals[0].teacher
        latest_at = max(proposal.parsed.at for proposal in proposals)
        latest = [proposal for proposal in proposals if proposal.parsed.at == latest_at]
        option_ids = {proposal.parsed.proposal_id for proposal in latest}
        answer = answer_by_teacher.get(process)
        chosen: _ValidProposal | None = None
        if answer is not None:
            if answer in option_ids:
                chosen = next(
                    proposal for proposal in latest if proposal.parsed.proposal_id == answer
                )
            else:
                _invalid_answer(issues)
        if len(latest) > 1:
            if answer is None:
                options = []
                for proposal in latest:
                    lessons, extras, roles = _kind_counts(proposal.parsed.cells)
                    options.append(
                        ProposalQuestionOption(
                            proposal_id=proposal.parsed.proposal_id,
                            lessons=lessons,
                            extras=extras,
                            roles=roles,
                            total_mode=proposal.parsed.mode == MODE_TOTAL,
                            full_days=len(proposal.parsed.full_days),
                        )
                    )
                questions.append(
                    ProposalQuestion(
                        teacher_id=process,
                        teacher_name=teacher.name,
                        options=tuple(options),
                    )
                )
        elif answer is None:
            chosen = latest[0]
        if chosen is None:
            continue
        marks, lunches = _expand_marks(chosen, school)
        selected.append(
            TeacherSelection(
                teacher_id=teacher.id,
                teacher_process=process,
                proposal_id=chosen.parsed.proposal_id,
                marks=marks,
                lunches=lunches,
            )
        )
    for process in answer_by_teacher:
        if process not in valid_by_teacher:
            _invalid_answer(issues)

    can_commit = not any(issue.severity == "error" for issue in issues) and not questions
    return ProposalAnalysis(
        can_commit=can_commit,
        counts=counts,
        questions=tuple(questions),
        issues=tuple(issues),
        selected=tuple(selected),
        valid_teacher_processes=tuple(valid_by_teacher),
    )


def selection_changes(
    stored: StoredAvailability,
    selection: TeacherSelection,
    visible_timeslot_ids: Collection[int],
) -> bool:
    """Whether writing ``selection`` changes the teacher's visible availability.

    Marks of week 1 outside the visible grids survive the import, so they do not
    count. Week 2 marks are cleared everywhere when the alternation is cleared.
    """
    new_marks = {(timeslot_id, 1, score) for timeslot_id, score in selection.marks}
    compared_marks = {
        (timeslot_id, week, score)
        for timeslot_id, week, score in stored.marks
        if week == 2 or timeslot_id in visible_timeslot_ids
    }
    new_lunches = {(weekday, 1, start_time) for weekday, start_time in selection.lunches}
    return not (
        stored.submitted
        and stored.alternation_start is None
        and compared_marks == new_marks
        and set(stored.lunches) == new_lunches
    )
