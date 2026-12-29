"""Reusable local school acceptance harness."""

from __future__ import annotations

import argparse
import asyncio
import base64
import csv
import io
import json
import math
import os
import random
import re
import sys
from collections import defaultdict
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from time import perf_counter
from typing import Any
from uuid import uuid4

import openpyxl

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

DEFAULT_OUTPUT_DIR = Path(".test-artifacts") / "acceptance"
_GRADE_RE = re.compile(r"\b(10|11|12)\b")
_LOCAL_DB_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "db"})
_ALLOWED_DB_NAME_RE = re.compile(r"^cronos_(?:test|acceptance)(?:_[a-z0-9]+)?\Z")
_NORMAL_ROOM_SOURCE_TYPE = "sala"


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def _parse_acceptance_db_target(raw_url: str, label: str) -> tuple[str, int, str]:
    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import ArgumentError

    try:
        url = make_url(raw_url)
    except ArgumentError as exc:
        raise ValueError(f"Invalid {label}: {exc}") from exc

    if url.get_backend_name() != "postgresql":
        raise ValueError(f"{label} must be a PostgreSQL URL, got {url.drivername!r}")

    host = (url.host or "").strip("[]").casefold()
    if host not in _LOCAL_DB_HOSTS:
        raise ValueError(
            f"{label} host {url.host!r} is not an allowed local host {sorted(_LOCAL_DB_HOSTS)}"
        )

    database = url.database or ""
    if not _ALLOWED_DB_NAME_RE.fullmatch(database):
        raise ValueError(
            f"Refusing acceptance run against database {database!r}; "
            "expected cronos_test[_*] or cronos_acceptance[_*]"
        )

    return host, url.port or 5432, database


def validate_acceptance_database_urls(database_url: str, bootstrap_url: str) -> None:
    """Ensure both acceptance URLs target the same local test/acceptance PostgreSQL database."""
    db_target = _parse_acceptance_db_target(database_url, "DATABASE_URL")
    bootstrap_target = _parse_acceptance_db_target(bootstrap_url, "BOOTSTRAP_DATABASE_URL")
    if db_target != bootstrap_target:
        raise ValueError(
            "DATABASE_URL and BOOTSTRAP_DATABASE_URL must target the same "
            f"(host, port, database), got {db_target} vs {bootstrap_target}"
        )


@dataclass(frozen=True)
class CalendarSpec:
    school_start_date: date
    school_hard_end_date: date
    preferred_end_date: date
    breaks: list[tuple[str, date, date]]
    general_holidays: list[tuple[str, date]]
    internship_flows: list[tuple[str, date, date, int | None]]


def resolve_sources_dir(handover_dir: Path) -> Path:
    """Resolve either a handover root containing ``fontes/`` or the directory itself."""
    fontes = handover_dir / "fontes"
    if fontes.is_dir():
        return fontes
    if handover_dir.is_dir():
        return handover_dir
    raise FileNotFoundError(f"Handover directory not found: {handover_dir}")


def csv_bytes(headers: Sequence[str], rows: Sequence[Sequence[object]]) -> bytes:
    """Encode a semicolon-delimited UTF-8 BOM CSV payload."""
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, delimiter=";", lineterminator="\r\n")
    writer.writerow(headers)
    for row in rows:
        writer.writerow(row)
    return b"\xef\xbb\xbf" + buf.getvalue().encode("utf-8")


def build_rooms_csv(rooms: Sequence[Mapping[str, Any]], *, active_only: bool = False) -> bytes:
    """Build a Cronos rooms import CSV from operational configuration room objects."""
    selected = (
        [r for r in rooms if r.get("ativa") and (r.get("lugares") or 0) > 0]
        if active_only
        else list(rooms)
    )
    return csv_bytes(
        ["Nome da sala", "Tipo de sala", "Capacidade"],
        [[r["codigo"], r["tipo"], r["lugares"]] for r in selected],
    )


def _coerce_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            pass
        for fmt in ("%d/%m/%Y", "%d-%m-%Y"):
            try:
                return datetime.strptime(text[:10], fmt).date()
            except ValueError:
                continue
    return None


def _extract_grade_level(label: str, raw_extra: Any) -> int | None:
    if isinstance(raw_extra, int) and raw_extra in (10, 11, 12):
        return raw_extra
    if raw_extra is not None:
        match = _GRADE_RE.search(str(raw_extra))
        if match:
            return int(match.group(1))
    match = _GRADE_RE.search(label)
    return int(match.group(1)) if match else None


def _classify_calendar_section(label_cf: str) -> str | None:
    if any(token in label_cf for token in ("interrup", "pausa", "férias", "ferias")):
        return "breaks"
    if "feriado" in label_cf:
        return "holidays"
    if any(token in label_cf for token in ("fluxo", "estágio", "estagio", "fct")):
        return "internships"
    if any(token in label_cf for token in ("dias", "sem aulas")):
        return "ignore"
    return None


def extract_calendar_spec(workbook_path: Path) -> CalendarSpec:
    """Parse school-year bounds, breaks, holidays, and FCT flows from ``Calendario.xlsx``."""
    wb = openpyxl.load_workbook(workbook_path, read_only=True, data_only=True)
    try:
        ws = wb["Calendário Escolar"]
        section: str | None = None
        explicit_start: date | None = None
        explicit_hard_end: date | None = None
        explicit_preferred: date | None = None
        breaks: list[tuple[str, date, date]] = []
        raw_holidays: list[tuple[str, date]] = []
        internship_flows: list[tuple[str, date, date, int | None]] = []
        period_dates: list[date] = []

        for row in ws.iter_rows(values_only=True):
            if not row or row[0] is None:
                continue
            label = str(row[0]).strip()
            if not label:
                continue
            label_cf = label.casefold()
            d1 = _coerce_date(row[1]) if len(row) > 1 else None
            d2 = _coerce_date(row[2]) if len(row) > 2 else None
            extra = row[3] if len(row) > 3 else None

            if d1 is None and d2 is None:
                new_section = _classify_calendar_section(label_cf)
                if new_section is not None:
                    section = new_section
                continue

            if section is None:
                if "prefer" in label_cf and d1 is not None and d2 is None:
                    explicit_preferred = d1
                    continue
                if (
                    any(token in label_cf for token in ("início", "inicio", "start"))
                    and d1 is not None
                    and d2 is None
                ):
                    explicit_start = d1
                    continue
                if (
                    any(token in label_cf for token in ("limite", "fim", "termo", "hard_end"))
                    and d1 is not None
                    and d2 is None
                ):
                    explicit_hard_end = d1
                    continue

            if section == "ignore":
                continue
            if section == "breaks" and d1 is not None and d2 is not None and d2 >= d1:
                breaks.append((label, d1, d2))
            elif section == "holidays" and d1 is not None and d2 is None:
                raw_holidays.append((label, d1))
            elif section == "internships" and d1 is not None and d2 is not None and d2 >= d1:
                internship_flows.append((label, d1, d2, _extract_grade_level(label, extra)))
            elif d1 is not None and d2 is not None and d2 >= d1:
                if any(token in label_cf for token in ("fluxo", "estágio", "estagio", "fct")):
                    internship_flows.append((label, d1, d2, _extract_grade_level(label, extra)))
                elif "período" in label_cf or "periodo" in label_cf:
                    period_dates.extend((d1, d2))
                else:
                    breaks.append((label, d1, d2))
            elif d1 is not None and "feriado" in label_cf:
                raw_holidays.append((label, d1))

        all_dates = (
            period_dates
            + [d for _, d, _ in breaks]
            + [d for _, _, d in breaks]
            + [d for _, d in raw_holidays]
        )
        school_start = explicit_start or (min(all_dates) if all_dates else date(2025, 9, 1))
        hard_end = explicit_hard_end or (
            max(all_dates) if all_dates else date(school_start.year + 1, 7, 31)
        )
        preferred_end = explicit_preferred or hard_end

        seen_holidays: set[tuple[str, date]] = set()
        general_holidays: list[tuple[str, date]] = []
        for h_name, h_date in raw_holidays:
            if not (school_start <= h_date <= hard_end):
                continue
            if any(b_start <= h_date <= b_end for _, b_start, b_end in breaks):
                continue
            key = (h_name, h_date)
            if key not in seen_holidays:
                seen_holidays.add(key)
                general_holidays.append(key)

        return CalendarSpec(
            school_start_date=school_start,
            school_hard_end_date=hard_end,
            preferred_end_date=preferred_end,
            breaks=breaks,
            general_holidays=general_holidays,
            internship_flows=internship_flows,
        )
    finally:
        wb.close()


def _detect_sumarios_layout(rows_iter: Sequence[tuple[Any, ...]]) -> tuple[int, dict[str, int]]:
    default_cols = {"cls": 0, "subj": 1, "dt": 3, "dur": 4, "mod": 7, "given": 11}
    for idx, row in enumerate(rows_iter[:5]):
        norm = [str(cell).strip().casefold() if cell is not None else "" for cell in row]
        if "turma" in norm and "disciplina" in norm and "dada" in norm:
            cols = {
                "cls": norm.index("turma"),
                "subj": norm.index("disciplina"),
                "dt": norm.index("data") if "data" in norm else 3,
                "dur": next(
                    (i for i, text in enumerate(norm) if text in ("duração", "duracao")),
                    4,
                ),
                "mod": next(
                    (i for i, text in enumerate(norm) if text in ("módulo", "modulo")),
                    7,
                ),
                "given": norm.index("dada"),
            }
            return idx + 1, cols
    return 2, default_cols


def _is_given_flag(value: Any) -> bool:
    if value is True:
        return True
    if isinstance(value, str):
        return value.strip().casefold() in {"true", "sim", "1"}
    return False


def aggregate_given_hours(
    workbook_path: Path, cutoff_date: date | None = None
) -> tuple[dict[tuple[str, str, str], float], date | None]:
    """Aggregate given lesson hours by ``(class, subject, module)`` from ``Sumarios.xlsx``."""
    wb = openpyxl.load_workbook(workbook_path, read_only=True, data_only=True)
    try:
        ws = wb["Sumários"]
        all_rows = list(ws.iter_rows(values_only=True))
        start_idx, cols = _detect_sumarios_layout(all_rows)
        entries: list[tuple[str, str, str, date, float]] = []
        max_col = max(cols.values())

        for row in all_rows[start_idx:]:
            if len(row) <= max_col or not _is_given_flag(row[cols["given"]]):
                continue
            lesson_date = _coerce_date(row[cols["dt"]])
            if lesson_date is None:
                continue
            mod_raw = row[cols["mod"]]
            mod = str(mod_raw).strip() if mod_raw is not None else ""
            if not mod:
                continue
            cls_code = str(row[cols["cls"]]).strip()
            subj = str(row[cols["subj"]]).strip()
            dur_raw = row[cols["dur"]]
            if dur_raw is None or (isinstance(dur_raw, str) and not dur_raw.strip()):
                continue
            dur_minutes = float(dur_raw)
            entries.append((cls_code, subj, mod, lesson_date, dur_minutes))

        effective_cutoff = (
            cutoff_date
            if cutoff_date is not None
            else max((entry[3] for entry in entries), default=None)
        )
        hours_by_key: dict[tuple[str, str, str], float] = defaultdict(float)
        for cls_code, subj, mod, lesson_date, dur_minutes in entries:
            if effective_cutoff is not None and lesson_date > effective_cutoff:
                continue
            hours_by_key[(cls_code, subj, mod)] += dur_minutes / 60.0

        return dict(hours_by_key), effective_cutoff
    finally:
        wb.close()


def fill_opening_hours_template(
    template_raw: bytes, given_hours: Mapping[tuple[str, str, str], float]
) -> tuple[bytes, int, float, dict[tuple[str, str, str], float]]:
    """Populate ``Horas já dadas`` and return unmatched given-hour keys with their hours."""
    reader = csv.reader(io.StringIO(template_raw.decode("utf-8-sig")), delimiter=";")
    headers = next(reader)
    col_cls = headers.index("Nome da turma")
    col_subj = headers.index("Nome da disciplina")
    col_mod = headers.index("Código do módulo")
    col_given = headers.index("Horas já dadas")

    matched_rows = 0
    matched_hours = 0.0
    template_keys: set[tuple[str, str, str]] = set()
    filled_rows: list[list[str]] = []
    for row in reader:
        key = (row[col_cls], row[col_subj], row[col_mod])
        template_keys.add(key)
        hours = given_hours.get(key, 0.0)
        if hours > 0:
            row[col_given] = f"{hours:g}"
            matched_rows += 1
            matched_hours += hours
        filled_rows.append(row)

    unmatched = {
        key: float(hours)
        for key, hours in given_hours.items()
        if hours > 0 and key not in template_keys
    }
    return csv_bytes(headers, filled_rows), matched_rows, matched_hours, unmatched


def _rewrite_sheet_rows(ws: Any, rows: Sequence[tuple[Any, ...]]) -> None:
    for row_idx, row_vals in enumerate(rows, start=2):
        for col_idx, val in enumerate(row_vals, start=1):
            ws.cell(row=row_idx, column=col_idx, value=val)


def permute_workbook_rows(source_path: Path, target_path: Path, *, seed: int = 42) -> None:
    """Write a deterministically row-shuffled DSD workbook preserving module order per subject."""
    rng = random.Random(seed)
    wb = openpyxl.load_workbook(source_path)
    try:
        ws_dsd = wb["DSD"]
        dsd_rows = [
            row
            for row in ws_dsd.iter_rows(min_row=2, values_only=True)
            if any(cell is not None for cell in row)
        ]
        rng.shuffle(dsd_rows)
        _rewrite_sheet_rows(ws_dsd, dsd_rows)

        ws_mat = wb["Matrizes"]
        mat_rows = [
            row
            for row in ws_mat.iter_rows(min_row=2, values_only=True)
            if any(cell is not None for cell in row)
        ]
        groups: dict[tuple[object, object, object], list[tuple[object, ...]]] = defaultdict(list)
        for row in mat_rows:
            groups[(row[1], row[2], row[3])].append(row)
        group_keys = list(groups)
        rng.shuffle(group_keys)
        shuffled_mat = [row for key in group_keys for row in groups[key]]
        _rewrite_sheet_rows(ws_mat, shuffled_mat)

        ws_abr = wb["Abreviaturas"]
        abr_rows = [
            row
            for row in ws_abr.iter_rows(min_row=2, values_only=True)
            if any(cell is not None for cell in row)
        ]
        rng.shuffle(abr_rows)
        _rewrite_sheet_rows(ws_abr, abr_rows)

        wb.save(target_path)
    finally:
        wb.close()


def corrupt_workbook_duplicate(
    source_path: Path, target_path: Path, *, sheet: str, col: int
) -> None:
    """Create a negative-test workbook by copying row 2 into row 3 in ``sheet``/``col``."""
    wb = openpyxl.load_workbook(source_path)
    try:
        ws = wb[sheet]
        ws.cell(row=3, column=col, value=ws.cell(row=2, column=col).value)
        wb.save(target_path)
    finally:
        wb.close()


def verify_expected_metrics(
    measured: Mapping[str, object], expected: Mapping[str, object]
) -> list[str]:
    """Compare measured acceptance metrics against an external expected-metrics mapping."""
    mismatches: list[str] = []
    for key, exp_val in expected.items():
        if key not in measured:
            mismatches.append(f"{key}: missing from measured metrics (expected {exp_val!r})")
            continue
        actual_val = measured[key]
        if (
            isinstance(exp_val, float)
            and isinstance(actual_val, (int, float))
            and not isinstance(actual_val, bool)
        ):
            if not math.isclose(float(actual_val), exp_val, rel_tol=1e-9, abs_tol=1e-6):
                mismatches.append(f"{key}: expected {exp_val!r}, got {actual_val!r}")
        elif actual_val != exp_val:
            mismatches.append(f"{key}: expected {exp_val!r}, got {actual_val!r}")
    return mismatches


def _field(item: Any, name: str) -> Any:
    return item[name] if isinstance(item, Mapping) else getattr(item, name)


def resolve_generation_dates(
    *,
    start: date | None,
    preferred_end: date | None,
    hard_end: date | None,
    existing_start: date | None,
    existing_preferred_end: date | None,
    existing_hard_end: date | None,
) -> tuple[date, date, date]:
    """Resolve generation dates from CLI flags with the stored school-year dates as fallback."""
    resolved_start = start if start is not None else existing_start
    resolved_preferred = preferred_end if preferred_end is not None else existing_preferred_end
    resolved_hard = hard_end if hard_end is not None else existing_hard_end
    missing = [
        name
        for name, value in (
            ("generation-start", resolved_start),
            ("preferred-end", resolved_preferred),
            ("hard-end", resolved_hard),
        )
        if value is None
    ]
    if missing:
        raise ValueError(
            "Missing generation dates (pass the CLI option or configure the school calendar): "
            + ", ".join(missing)
        )
    if not (resolved_start <= resolved_preferred <= resolved_hard):
        raise ValueError(
            "Invalid generation dates: expected start <= preferred-end <= hard-end, got "
            f"{resolved_start.isoformat()}, {resolved_preferred.isoformat()}, "
            f"{resolved_hard.isoformat()}"
        )
    return resolved_start, resolved_preferred, resolved_hard


def clamp_preferred_end(existing_preferred: date, start: date, hard_end: date) -> date:
    """Keep the stored preferred end inside the year window during a bounds update."""
    return min(max(existing_preferred, start), hard_end)


def summarize_unplaced(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Summarize unplaced demand rows; a module of a joint unit counts once in the totals."""
    total_minutes = 0
    classes_with_unplaced: set[str] = set()
    minutes_by_class: dict[str, int] = defaultdict(int)
    cause_counts: dict[str, int] = defaultdict(int)
    cause_minutes: dict[str, int] = defaultdict(int)
    seen_units: set[tuple[str, Any]] = set()
    for row in rows:
        minutes = int(row["unplaced_minutes"])
        if minutes <= 0:
            continue
        class_key = str(row["class_id"])
        minutes_by_class[class_key] += minutes
        classes_with_unplaced.add(class_key)
        cause_counts[str(row["cause_code"])] += 1
        unit = row.get("teaching_unit_key")
        key = (unit, row.get("module_id"))
        if unit is None or key not in seen_units:
            total_minutes += minutes
            cause_minutes[str(row["cause_code"])] += minutes
            seen_units.add(key)
    return {
        "total_minutes": total_minutes,
        "classes_with_unplaced": len(classes_with_unplaced),
        "minutes_by_class": dict(sorted(minutes_by_class.items())),
        "cause_counts": dict(sorted(cause_counts.items())),
        "cause_minutes": dict(sorted(cause_minutes.items())),
    }


def summarize_progression_risk(progression: Any) -> dict[str, Any]:
    """Count progression classes per risk status and hour-budget flags."""
    by_status = {"DOES_NOT_FIT": 0, "NEEDS_EXTENSION": 0, "ON_TRACK": 0}
    above_35 = 0
    for class_row in _field(progression, "classes"):
        status = str(_field(class_row, "risk_status"))
        by_status[status] = by_status.get(status, 0) + 1
        if _field(class_row, "above_35_hours"):
            above_35 += 1
    return {
        "classes_by_risk_status": by_status,
        "classes_above_35_hours": above_35,
        "is_estimate": bool(_field(progression, "is_estimate")),
    }


def sample_progression(
    classes: Sequence[Any], teachers: Sequence[Any]
) -> dict[str, list[dict[str, Any]]]:
    """Pick a small human-check sample of at-risk classes and the most loaded teachers."""
    class_rows = list(classes)
    at_risk = [
        row
        for row in class_rows
        if _field(row, "risk_status") in ("DOES_NOT_FIT", "NEEDS_EXTENSION")
    ]
    non_at_risk = [
        row
        for row in class_rows
        if _field(row, "risk_status") not in ("DOES_NOT_FIT", "NEEDS_EXTENSION")
    ]
    ordered_classes = at_risk + non_at_risk
    class_sample = [
        {
            "class_id": _field(row, "class_id"),
            "class_name": _field(row, "class_name"),
            "risk_status": _field(row, "risk_status"),
            "total_minutes": _field(row, "total_minutes"),
            "executed_minutes": _field(row, "executed_minutes"),
            "remaining_minutes": _field(row, "remaining_minutes"),
            "required_weekly_hours": _field(row, "required_weekly_hours"),
            "pace": _field(row, "required_weekly_hours"),
            "weeks_left": _field(row, "weeks_left"),
        }
        for row in ordered_classes[:3]
    ]
    ranked_teachers = sorted(
        list(teachers),
        key=lambda row: (
            _field(row, "required_weekly_hours") is None,
            -float(_field(row, "required_weekly_hours") or 0.0),
        ),
    )
    teacher_sample = [
        {
            "teacher_id": _field(row, "teacher_id"),
            "teacher_name": _field(row, "teacher_name"),
            "total_minutes": _field(row, "total_minutes"),
            "executed_minutes": _field(row, "executed_minutes"),
            "remaining_minutes": _field(row, "remaining_minutes"),
            "required_weekly_hours": _field(row, "required_weekly_hours"),
            "pace": _field(row, "required_weekly_hours"),
        }
        for row in ranked_teachers[:2]
    ]
    return {"classes": class_sample, "teachers": teacher_sample}


def check_lesson_teachers(
    lessons: Sequence[Mapping[str, Any]],
    expected_by_assignment_module: Mapping[tuple[int, int], int],
) -> dict[str, Any]:
    """Verify each scheduled lesson slice is taught by the teacher of its module."""
    mismatches: list[dict[str, Any]] = []
    for lesson in lessons:
        key = (int(lesson["assignment_id"]), int(lesson["module_id"]))
        actual = lesson["teacher_id"]
        expected = expected_by_assignment_module.get(key)
        if expected is None or actual != expected:
            mismatches.append(
                {
                    "assignment_id": key[0],
                    "module_id": key[1],
                    "expected_teacher_id": expected,
                    "actual_teacher_id": actual,
                }
            )
    return {
        "checked": len(lessons),
        "mismatch_count": len(mismatches),
        "mismatches": mismatches,
    }


def select_room_types_to_merge(rows: Sequence[tuple[int, str]]) -> list[int]:
    """Pick active room types whose name folds to the source type moved to Normal."""
    from app.services.bulk_import_policy import fold_text

    return [
        int(room_type_id)
        for room_type_id, type_name in rows
        if fold_text(str(type_name or "")) == _NORMAL_ROOM_SOURCE_TYPE
    ]


def summarize_snapshot_error(code: str, public_context: Mapping[str, Any] | None) -> str:
    """Describe a snapshot configuration error with room issue counts only."""
    message = f"Generation snapshot configuration error {code}"
    issues = (public_context or {}).get("room_issues")
    if isinstance(issues, Sequence) and issues:
        by_reason: dict[str, int] = defaultdict(int)
        by_type: dict[str, int] = defaultdict(int)
        for issue in issues:
            if not isinstance(issue, Mapping):
                continue
            by_reason[str(issue.get("reason", "UNKNOWN"))] += 1
            by_type[str(issue.get("required_room_type_name", "UNKNOWN"))] += 1
        message += (
            f"; room_issues={len(issues)}"
            f" by_reason={dict(sorted(by_reason.items()))}"
            f" by_required_room_type_name={dict(sorted(by_type.items()))}"
        )
    return message


def fold_dsd_minutes_by_class(rows: Sequence[tuple[str, int | None]]) -> dict[str, int]:
    """Sum raw DSD required minutes per class name."""
    totals: dict[str, int] = defaultdict(int)
    for class_name, minutes in rows:
        totals[class_name] += int(minutes or 0)
    return dict(totals)


def cross_check_progression_hours(
    progression_classes: Sequence[Any],
    dsd_minutes_by_class: Mapping[str, float],
    given_minutes_by_class: Mapping[str, float],
    *,
    tolerance: float = 1e-6,
) -> dict[str, Any]:
    """Compare progression minutes with DSD required minutes and Sumarios given minutes."""
    mismatches: list[dict[str, Any]] = []
    progression_by_name = {
        str(_field(class_row, "class_name")): class_row for class_row in progression_classes
    }
    progression_names = set(progression_by_name)
    for source_label, source_map in (
        ("dsd", dsd_minutes_by_class),
        ("sumarios", given_minutes_by_class),
    ):
        source_names = {str(name) for name in source_map}
        for name in sorted(source_names - progression_names):
            mismatches.append(
                {
                    "class_name": name,
                    "field": "missing_from_progression",
                    "source": source_label,
                    "expected": "present",
                    "actual": "missing",
                }
            )
        for name in sorted(progression_names - source_names):
            mismatches.append(
                {
                    "class_name": name,
                    "field": f"missing_from_{source_label}",
                    "expected": "present",
                    "actual": "missing",
                }
            )
    compared_names = (
        progression_names
        & {str(name) for name in dsd_minutes_by_class}
        & {str(name) for name in given_minutes_by_class}
    )
    for name in sorted(compared_names):
        class_row = progression_by_name[name]
        total = float(_field(class_row, "total_minutes"))
        executed = float(_field(class_row, "executed_minutes"))
        expected_total = float(dsd_minutes_by_class.get(name, 0.0))
        expected_executed = float(given_minutes_by_class.get(name, 0.0))
        if not math.isclose(total, expected_total, rel_tol=0.0, abs_tol=tolerance):
            mismatches.append(
                {
                    "class_name": name,
                    "field": "total_minutes",
                    "expected": expected_total,
                    "actual": total,
                }
            )
        if not math.isclose(executed, expected_executed, rel_tol=0.0, abs_tol=tolerance):
            mismatches.append(
                {
                    "class_name": name,
                    "field": "executed_minutes",
                    "expected": expected_executed,
                    "actual": executed,
                }
            )
    return {
        "checked": len(progression_classes),
        "mismatch_count": len(mismatches),
        "mismatches": mismatches,
    }


def plan_teacher_blackout(
    slots: Sequence[Mapping[str, Any]], *, remaining_minutes: float, weeks_left: float
) -> dict[str, Any]:
    """Mark whole weekdays impossible until the teacher's remaining capacity drops below demand."""
    minutes_by_day: dict[int, int] = defaultdict(int)
    slot_ids_by_day: dict[int, list[int]] = defaultdict(list)
    for slot in slots:
        day = int(slot["day_of_week"])
        minutes_by_day[day] += int(slot["minutes"])
        slot_ids_by_day[day].append(int(slot["slot_id"]))

    effective_weeks = max(float(weeks_left), 0.0)
    capacity = sum(minutes_by_day.values()) * effective_weeks
    blackout_days: list[int] = []
    blackout_slot_ids: list[int] = []
    if remaining_minutes > 0:
        for day in sorted(minutes_by_day, reverse=True):
            if capacity < float(remaining_minutes):
                break
            blackout_days.append(day)
            blackout_slot_ids.extend(sorted(slot_ids_by_day[day]))
            capacity -= minutes_by_day[day] * effective_weeks
    return {
        "blackout_days": blackout_days,
        "blackout_slot_ids": blackout_slot_ids,
        "remaining_capacity_minutes": float(capacity),
        "weekly_minutes_by_day": {str(day): minutes_by_day[day] for day in sorted(minutes_by_day)},
        "weeks_left": effective_weeks,
    }


def rss_to_mib(raw_value: float, *, platform: str = sys.platform) -> float:
    """Convert ``ru_maxrss`` (KiB on Linux, bytes on macOS) to MiB."""
    if platform == "darwin":
        return raw_value / (1024.0 * 1024.0)
    return raw_value / 1024.0


def peak_memory_mib() -> float:
    """Return the running process peak resident memory (``ru_maxrss``) in MiB."""
    try:
        import resource
    except ImportError as exc:
        raise RuntimeError("Peak memory measurement requires the POSIX resource module.") from exc
    return rss_to_mib(float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss))


def _encode_b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _make_actor(org_id: int, account_id: int, membership_id: int, clerk_user_id: str) -> Any:
    from app.core.auth import Actor

    return Actor(
        account_id=account_id,
        clerk_user_id=clerk_user_id,
        organization_id=org_id,
        membership_id=membership_id,
        can_admin=True,
        can_teach=False,
        teacher_id=None,
    )


async def _create_org_and_founder(
    bootstrap_factory: Any,
    app_factory: Any,
    *,
    org_name: str,
    clerk_org_id: str,
    clerk_user_id: str,
    email: str,
) -> tuple[int, int, int, Any]:
    from app import models
    from app.db.tenant import set_async_tenant_context
    from app.legal import CURRENT_DPA_VERSION, CURRENT_PRIVACY_VERSION, CURRENT_TERMS_VERSION
    from app.services import room_type_service

    async with bootstrap_factory() as db:
        org = models.Organization(
            name=org_name,
            clerk_org_id=clerk_org_id,
            plan_status=models.OrganizationPlanStatus.active,
            foundation_status=models.OrganizationFoundationStatus.COMPLETED,
            foundation_completed_at=datetime.now(UTC),
        )
        db.add(org)
        await db.flush()
        user = models.User(
            clerk_user_id=clerk_user_id,
            email=email,
            name="Diretor Aceitacao",
        )
        db.add(user)
        await db.flush()
        membership = models.OrganizationMembership(
            organization_id=org.id,
            account_id=user.id,
            organization_display_name="Diretor Aceitacao",
            lifecycle_status=models.MembershipLifecycleStatus.active,
            access_status=models.MembershipAccessStatus.active,
            can_admin=True,
            can_teach=False,
        )
        db.add(membership)
        await db.flush()
        db.add(
            models.OrganizationLegalAcceptance(
                organization_id=org.id,
                accepted_by_membership_id_snapshot=membership.id,
                authority_confirmed=True,
                terms_version=CURRENT_TERMS_VERSION,
                dpa_version=CURRENT_DPA_VERSION,
                privacy_version=CURRENT_PRIVACY_VERSION,
            )
        )
        await db.commit()
        org_id, user_id, membership_id = org.id, user.id, membership.id

    async with app_factory() as db:
        await set_async_tenant_context(db, org_id)
        await room_type_service.ensure_initial_room_types(db, org_id)
        await db.commit()

    return (
        org_id,
        user_id,
        membership_id,
        _make_actor(org_id, user_id, membership_id, clerk_user_id),
    )


async def _configure_calendar(
    session_factory: Any,
    org_id: int,
    membership_id: int,
    cal_spec: CalendarSpec,
) -> int:
    from app import models, schemas
    from app.db.tenant import set_async_tenant_context
    from app.services import settings_service

    async with session_factory() as db:
        await set_async_tenant_context(db, org_id)
        await settings_service.upsert_settings(
            db,
            org_id,
            schemas.OrganizationSettingsUpsert(
                school_start_date=cal_spec.school_start_date,
                school_hard_end_date=cal_spec.school_hard_end_date,
                preferred_end_date=cal_spec.preferred_end_date,
                repair_stability_window_days=14,
                automatic_holidays_enabled=False,
            ),
            changed_by_membership_id=membership_id,
        )
        grid_res = await settings_service.save_and_regenerate_grid(
            db,
            org_id,
            schemas.GridConfigurationCommand(
                grid_settings=schemas.OrganizationGridSettingsUpsert(
                    lunch_window_start=time(12, 30),
                    lunch_window_end=time(14, 30),
                    lunch_min_duration_minutes=60,
                ),
                timeslots=schemas.TimeslotBulkCreate(
                    days_of_week=[0, 1, 2, 3, 4],
                    start_time=time(9, 0),
                    end_time=time(18, 30),
                    slot_duration_minutes=60,
                    break_duration_minutes=10,
                    break_overrides=[],
                ),
            ),
            changed_by_membership_id=membership_id,
        )
        for b_name, b_start, b_end in cal_spec.breaks:
            await settings_service.create_calendar_event(
                db,
                org_id,
                schemas.SchoolCalendarEventCreate(
                    name=b_name,
                    start_date=b_start,
                    end_date=b_end,
                    event_type=models.CalendarEventType.school_break,
                ),
                changed_by_membership_id=membership_id,
            )
        for h_name, h_date in cal_spec.general_holidays:
            await settings_service.create_calendar_event(
                db,
                org_id,
                schemas.SchoolCalendarEventCreate(
                    name=h_name,
                    start_date=h_date,
                    end_date=h_date,
                    event_type=models.CalendarEventType.national_holiday,
                ),
                changed_by_membership_id=membership_id,
            )
        await db.commit()
        return int(grid_res.generated_count)


async def _import_rooms(
    session_factory: Any,
    org_id: int,
    actor: Any,
    rooms: Sequence[Mapping[str, Any]],
    output_dir: Path,
) -> dict[str, int]:
    from sqlalchemy import func, select

    from app import models, schemas
    from app.db.tenant import set_async_tenant_context
    from app.services import bulk_import_service

    all_rooms_csv = build_rooms_csv(rooms, active_only=False)
    active_rooms_csv = build_rooms_csv(rooms, active_only=True)
    (output_dir / "rooms_all.csv").write_bytes(all_rooms_csv)
    (output_dir / "rooms_active_valid.csv").write_bytes(active_rooms_csv)

    async with session_factory() as db:
        await set_async_tenant_context(db, org_id)
        val_all = await bulk_import_service.validate(
            db,
            schemas.BulkImportFilesRequest(
                files=schemas.BulkImportFiles(
                    rooms=schemas.BulkImportFilePayload(
                        filename="rooms_all.csv", content_base64=_encode_b64(all_rooms_csv)
                    )
                )
            ),
            org_id,
        )
        all_errors = [i for i in val_all.issues if i.severity == "error"]

        active_req = schemas.BulkImportFilesRequest(
            files=schemas.BulkImportFiles(
                rooms=schemas.BulkImportFilePayload(
                    filename="rooms_active_valid.csv",
                    content_base64=_encode_b64(active_rooms_csv),
                )
            )
        )
        val_active = await bulk_import_service.validate(db, active_req, org_id)
        _require(val_active.can_commit, f"Active rooms validation failed: {val_active.issues}")
        commit_rooms = await bulk_import_service.commit_import(db, active_req, org_id, actor)
        await db.commit()
        await set_async_tenant_context(db, org_id)

        db_rooms_count = await db.scalar(
            select(func.count())
            .select_from(models.Room)
            .where(models.Room.organization_id == org_id, models.Room.is_archived.is_(False))
        )
        db_room_types_count = await db.scalar(
            select(func.count())
            .select_from(models.SchoolRoomType)
            .where(
                models.SchoolRoomType.organization_id == org_id,
                models.SchoolRoomType.is_archived.is_(False),
            )
        )
        return {
            "rooms_all_validation_errors": len(all_errors),
            "rooms_committed": int(commit_rooms.created_counts["rooms"]),
            "rooms_active_db": int(db_rooms_count or 0),
            "room_types_db": int(db_room_types_count or 0),
        }


async def _snapshot_dsd_ids(db: Any, org_id: int) -> dict[str, list[Any]]:
    from sqlalchemy import select

    from app import models

    return {
        "teachers": sorted(
            (
                await db.execute(
                    select(models.Teacher.process_number, models.Teacher.id).where(
                        models.Teacher.organization_id == org_id
                    )
                )
            ).all()
        ),
        "classes": sorted(
            (
                await db.execute(
                    select(models.Class.external_code, models.Class.id).where(
                        models.Class.organization_id == org_id
                    )
                )
            ).all()
        ),
        "subjects": sorted(
            (
                await db.execute(
                    select(models.Subject.name, models.Subject.id).where(
                        models.Subject.organization_id == org_id
                    )
                )
            ).all()
        ),
        "modules": sorted(
            (
                await db.execute(
                    select(models.Module.subject_id, models.Module.code, models.Module.id).where(
                        models.Module.organization_id == org_id
                    )
                )
            ).all()
        ),
    }


async def _collect_dsd_metrics(
    db: Any, org_id: int, dsd_path: Path, dsd_preview: Any
) -> tuple[dict[str, Any], list[Any]]:
    from sqlalchemy import select

    from app import models

    teachers_rows = (
        await db.execute(
            select(
                models.Teacher.id,
                models.OrganizationMembership.lifecycle_status,
                models.OrganizationMembership.can_teach,
            )
            .join(
                models.OrganizationMembership,
                models.OrganizationMembership.id == models.Teacher.organization_membership_id,
            )
            .where(models.Teacher.organization_id == org_id)
        )
    ).all()
    active_teachers = sum(
        1
        for r in teachers_rows
        if r.lifecycle_status == models.MembershipLifecycleStatus.active and r.can_teach
    )
    inactive_teacher_ids = {
        r.id
        for r in teachers_rows
        if not (r.lifecycle_status == models.MembershipLifecycleStatus.active and r.can_teach)
    }

    classes_rows = (
        await db.execute(
            select(models.Class.id, models.Class.grade_level).where(
                models.Class.organization_id == org_id, models.Class.is_archived.is_(False)
            )
        )
    ).all()

    csm_rows = (
        await db.execute(
            select(
                models.class_subject_module.c.class_subject_link_id,
                models.class_subject_module.c.module_id,
                models.class_subject_module.c.teacher_id,
                models.class_subject_module.c.required_minutes,
                models.ClassSubjectLink.teacher_id.label("link_teacher_id"),
                models.Module.required_minutes.label("cat_minutes"),
            )
            .select_from(models.class_subject_module)
            .join(
                models.ClassSubjectLink,
                (models.ClassSubjectLink.id == models.class_subject_module.c.class_subject_link_id)
                & (
                    models.ClassSubjectLink.organization_id
                    == models.class_subject_module.c.organization_id
                ),
            )
            .join(
                models.Module,
                (models.Module.id == models.class_subject_module.c.module_id)
                & (models.Module.organization_id == models.class_subject_module.c.organization_id),
            )
            .where(models.class_subject_module.c.organization_id == org_id)
        )
    ).all()

    total_class_minutes = sum(
        (r.required_minutes if r.required_minutes is not None else r.cat_minutes) for r in csm_rows
    )
    modules_with_inactive_teacher = sum(
        1
        for r in csm_rows
        if (r.teacher_id if r.teacher_id is not None else r.link_teacher_id) in inactive_teacher_ids
    )

    jg_rows = (
        await db.scalars(
            select(models.JointLessonGroup).where(models.JointLessonGroup.organization_id == org_id)
        )
    ).all()
    jgm_rows = (
        await db.execute(
            select(
                models.joint_lesson_group_member.c.group_id,
                models.joint_lesson_group_member.c.class_subject_link_id,
            ).where(models.joint_lesson_group_member.c.organization_id == org_id)
        )
    ).all()
    links_by_group: dict[int, list[int]] = defaultdict(list)
    for gid, lid in jgm_rows:
        links_by_group[gid].append(lid)

    jgmod_rows = (
        await db.execute(
            select(
                models.joint_lesson_group_module.c.group_id,
                models.joint_lesson_group_module.c.module_id,
            ).where(models.joint_lesson_group_module.c.organization_id == org_id)
        )
    ).all()
    mods_by_group: dict[int, set[int]] = defaultdict(set)
    for gid, mid in jgmod_rows:
        mods_by_group[gid].add(mid)

    csm_by_link_mod = {
        (r.class_subject_link_id, r.module_id): (
            r.teacher_id if r.teacher_id is not None else r.link_teacher_id,
            r.required_minutes if r.required_minutes is not None else r.cat_minutes,
        )
        for r in csm_rows
    }
    joint_link_mod_seen: set[tuple[int, int]] = set()
    joint_groups_multi_teacher = 0
    teacher_minutes_from_db = 0
    for gid, link_ids in links_by_group.items():
        group_teachers: set[int] = set()
        for mid in mods_by_group[gid]:
            eff_t, eff_m = csm_by_link_mod[(link_ids[0], mid)]
            if eff_t is not None:
                teacher_minutes_from_db += eff_m
            for lid in link_ids:
                joint_link_mod_seen.add((lid, mid))
                t_id, _ = csm_by_link_mod[(lid, mid)]
                if t_id is not None:
                    group_teachers.add(t_id)
        if len(group_teachers) > 1:
            joint_groups_multi_teacher += 1

    for (lid, mid), (eff_t, eff_m) in csm_by_link_mod.items():
        if (lid, mid) not in joint_link_mod_seen and eff_t is not None:
            teacher_minutes_from_db += eff_m

    wb_dsd = openpyxl.load_workbook(dsd_path, read_only=True, data_only=True)
    try:
        zero_hour_rows = sum(
            1
            for idx, row in enumerate(wb_dsd["Matrizes"].iter_rows(values_only=True), start=1)
            if idx > 1 and row[1] is not None and row[6] == 0
        )
    finally:
        wb_dsd.close()

    load_diffs = [i for i in dsd_preview.issues if i.code == "annual_load_differs"]
    metrics = {
        "teachers_total": len(teachers_rows),
        "teachers_active": active_teachers,
        "teachers_inactive": len(teachers_rows) - active_teachers,
        "classes": len(classes_rows),
        "class_subject_modules": len(csm_rows),
        "zero_hour_rows": zero_hour_rows,
        "joint_pairs_deduced": len(dsd_preview.joint_pairs),
        "joint_groups": len(jg_rows),
        "joint_groups_multi_teacher": joint_groups_multi_teacher,
        "teacher_hours_dedup": teacher_minutes_from_db / 60,
        "class_hours_with_joint": total_class_minutes / 60,
        "workload_discrepancies": len(load_diffs),
        "modules_with_inactive_teacher": modules_with_inactive_teacher,
    }
    return metrics, classes_rows


async def _import_dsd_and_verify_invariants(
    session_factory: Any,
    org_id: int,
    membership_id: int,
    actor: Any,
    sources_dir: Path,
    cfg: Mapping[str, Any],
    cal_spec: CalendarSpec,
    output_dir: Path,
) -> tuple[dict[str, Any], dict[str, float]]:
    from app import models, schemas
    from app.db.tenant import set_async_tenant_context
    from app.services import school_plan_service, settings_service

    dsd_path = sources_dir / "DSD.xlsx"
    dsd_bytes = dsd_path.read_bytes()
    class_sizes_answers = [
        schemas.SchoolWorkbookClassSize(class_code=t["codigo"], size=int(t["alunos"]))
        for t in cfg["turmas"]
    ]
    dsd_request = schemas.SchoolWorkbookRequest(
        file=schemas.BulkImportFilePayload(
            filename="DSD.xlsx", content_base64=_encode_b64(dsd_bytes)
        ),
        answers=schemas.SchoolWorkbookAnswers(class_sizes=class_sizes_answers, joint_partners=[]),
    )

    async with session_factory() as db:
        await set_async_tenant_context(db, org_id)
        t0 = perf_counter()
        dsd_preview = await school_plan_service.validate(db, dsd_request, org_id)
        dsd_validate_s = perf_counter() - t0
        dsd_errors = [i for i in dsd_preview.issues if i.severity == "error"]
        _require(dsd_preview.can_commit, f"DSD cannot commit: {dsd_errors}")
        _require(not dsd_preview.questions, f"Unexpected DSD questions: {dsd_preview.questions}")

        t0 = perf_counter()
        await school_plan_service.commit_import(db, dsd_request, org_id, actor)
        await db.commit()
        await set_async_tenant_context(db, org_id)
        dsd_commit_s = perf_counter() - t0
        _require(dsd_commit_s < 30.0, f"DSD commit took {dsd_commit_s:.2f}s (>= 30.0s)")

        metrics, classes_rows = await _collect_dsd_metrics(db, org_id, dsd_path, dsd_preview)

        for flow_name, flow_start, flow_end, grade_level in cal_spec.internship_flows:
            target_ids = sorted(
                r.id for r in classes_rows if grade_level is None or r.grade_level == grade_level
            )
            if target_ids:
                await settings_service.create_calendar_event(
                    db,
                    org_id,
                    schemas.SchoolCalendarEventCreate(
                        name=flow_name,
                        start_date=flow_start,
                        end_date=flow_end,
                        event_type=models.CalendarEventType.internship_flow,
                        class_ids=target_ids,
                    ),
                    changed_by_membership_id=membership_id,
                )
        await db.commit()
        await set_async_tenant_context(db, org_id)

        dsd_preview2 = await school_plan_service.validate(db, dsd_request, org_id)
        dsd_commit2 = await school_plan_service.commit_import(db, dsd_request, org_id, actor)
        await db.commit()
        await set_async_tenant_context(db, org_id)
        _require(
            not dsd_preview2.change_counts,
            f"DSD re-validate not idempotent: {dsd_preview2.change_counts}",
        )
        _require(
            not dsd_commit2.change_counts,
            f"DSD re-commit not idempotent: {dsd_commit2.change_counts}",
        )

        before_ids = await _snapshot_dsd_ids(db, org_id)
        perm_path = output_dir / "DSD_permuted.xlsx"
        permute_workbook_rows(dsd_path, perm_path, seed=42)
        perm_req = schemas.SchoolWorkbookRequest(
            file=schemas.BulkImportFilePayload(
                filename=perm_path.name, content_base64=_encode_b64(perm_path.read_bytes())
            ),
            answers=schemas.SchoolWorkbookAnswers(
                class_sizes=class_sizes_answers, joint_partners=[]
            ),
        )
        perm_preview = await school_plan_service.validate(db, perm_req, org_id)
        _require(perm_preview.can_commit, "Permuted DSD cannot commit")
        _require(
            not perm_preview.change_counts,
            f"Permuted DSD preview changed: {perm_preview.change_counts}",
        )
        perm_commit = await school_plan_service.commit_import(db, perm_req, org_id, actor)
        await db.commit()
        await set_async_tenant_context(db, org_id)
        _require(
            not perm_commit.change_counts,
            f"Permuted DSD commit changed: {perm_commit.change_counts}",
        )
        _require(
            before_ids == await _snapshot_dsd_ids(db, org_id),
            "Permuted DSD changed persisted IDs",
        )

        bad_proc_path = output_dir / "DSD_invalid_dup_process.xlsx"
        corrupt_workbook_duplicate(dsd_path, bad_proc_path, sheet="DSD", col=1)
        bad_proc_req = schemas.SchoolWorkbookRequest(
            file=schemas.BulkImportFilePayload(
                filename=bad_proc_path.name, content_base64=_encode_b64(bad_proc_path.read_bytes())
            ),
            answers=schemas.SchoolWorkbookAnswers(
                class_sizes=class_sizes_answers, joint_partners=[]
            ),
        )
        bad_proc_preview = await school_plan_service.validate(db, bad_proc_req, org_id)
        _require(not bad_proc_preview.can_commit, "Duplicate process workbook should not commit")
        _require(
            any(
                i.severity == "error"
                and i.code == "process_number_repeated"
                and i.resource == "DSD"
                and i.line == 3
                and i.field == "A3"
                for i in bad_proc_preview.issues
            ),
            "Missing process_number_repeated error at DSD A3",
        )

        bad_mod_path = output_dir / "DSD_invalid_dup_module.xlsx"
        corrupt_workbook_duplicate(dsd_path, bad_mod_path, sheet="Matrizes", col=5)
        bad_mod_req = schemas.SchoolWorkbookRequest(
            file=schemas.BulkImportFilePayload(
                filename=bad_mod_path.name, content_base64=_encode_b64(bad_mod_path.read_bytes())
            ),
            answers=schemas.SchoolWorkbookAnswers(
                class_sizes=class_sizes_answers, joint_partners=[]
            ),
        )
        bad_mod_preview = await school_plan_service.validate(db, bad_mod_req, org_id)
        _require(not bad_mod_preview.can_commit, "Duplicate module workbook should not commit")
        _require(
            any(
                i.severity == "error"
                and i.code == "module_repeated"
                and i.resource == "Matrizes"
                and i.line == 3
                and i.field == "E3"
                for i in bad_mod_preview.issues
            ),
            "Missing module_repeated error at Matrizes E3",
        )

    return metrics, {"dsd_validate_s": dsd_validate_s, "dsd_commit_s": dsd_commit_s}


async def _import_opening_hours(
    session_factory: Any,
    org_id: int,
    actor: Any,
    sources_dir: Path,
    cutoff_date: date | None,
    output_dir: Path,
) -> tuple[
    dict[str, Any],
    dict[str, float],
    dict[tuple[str, str, str], float],
    dict[tuple[str, str, str], float],
]:
    from sqlalchemy import func, select

    from app import models, schemas
    from app.db.tenant import set_async_tenant_context
    from app.scheduler.infrastructure.models import (
        CurricularAssignment,
        CurricularExecution,
        CurricularExecutionCredit,
    )
    from app.services import bulk_import_service
    from app.services.bulk_import_policy import OPENING_HOURS

    async with session_factory() as db:
        await set_async_tenant_context(db, org_id)
        t0 = perf_counter()
        template_raw = await bulk_import_service.template_bytes(db, org_id, OPENING_HOURS)
        tpl_s = perf_counter() - t0
    (output_dir / "Cronos_HorasJaDadas_Template.csv").write_bytes(template_raw)

    given_hours, effective_cutoff = aggregate_given_hours(
        sources_dir / "Sumarios.xlsx", cutoff_date=cutoff_date
    )
    filled_csv, matched_rows, matched_hours, unmatched_given_hours = fill_opening_hours_template(
        template_raw, given_hours
    )
    matched_given_hours = {
        key: hours for key, hours in given_hours.items() if key not in unmatched_given_hours
    }
    (output_dir / "Cronos_HorasJaDadas_Filled.csv").write_bytes(filled_csv)

    oh_request = schemas.BulkImportFilesRequest(
        files=schemas.BulkImportFiles(
            opening_hours=schemas.BulkImportFilePayload(
                filename="Cronos_HorasJaDadas_Filled.csv",
                content_base64=_encode_b64(filled_csv),
            )
        )
    )

    async with session_factory() as db:
        await set_async_tenant_context(db, org_id)
        t0 = perf_counter()
        oh_val = await bulk_import_service.validate(db, oh_request, org_id)
        oh_val_s = perf_counter() - t0
        oh_errors = [i for i in oh_val.issues if i.severity == "error"]
        _require(oh_val.can_commit, f"Opening hours validation errors: {oh_errors[:5]}")
        _require(not oh_errors, f"Unexpected opening hours errors: {oh_errors[:5]}")

        t0 = perf_counter()
        oh_commit = await bulk_import_service.commit_import(db, oh_request, org_id, actor)
        await db.commit()
        await set_async_tenant_context(db, org_id)
        oh_commit_s = perf_counter() - t0

        total_credited_min = await db.scalar(
            select(func.coalesce(func.sum(CurricularExecutionCredit.delta_minutes), 0)).where(
                CurricularExecutionCredit.organization_id == org_id
            )
        )
        credited_rows = (
            await db.execute(
                select(
                    CurricularAssignment.class_id,
                    CurricularAssignment.subject_id,
                    CurricularExecutionCredit.module_id,
                    func.sum(CurricularExecutionCredit.delta_minutes),
                )
                .select_from(CurricularExecutionCredit)
                .join(
                    CurricularExecution,
                    (CurricularExecution.id == CurricularExecutionCredit.execution_id)
                    & (CurricularExecution.organization_id == org_id),
                )
                .join(
                    CurricularAssignment,
                    (CurricularAssignment.id == CurricularExecution.assignment_id)
                    & (CurricularAssignment.organization_id == org_id),
                )
                .where(CurricularExecutionCredit.organization_id == org_id)
                .group_by(
                    CurricularAssignment.class_id,
                    CurricularAssignment.subject_id,
                    CurricularExecutionCredit.module_id,
                )
            )
        ).all()
        req_rows = (
            await db.execute(
                select(
                    models.ClassSubjectLink.class_id,
                    models.ClassSubjectLink.subject_id,
                    models.class_subject_module.c.module_id,
                    func.coalesce(
                        models.class_subject_module.c.required_minutes,
                        models.Module.required_minutes,
                    ),
                )
                .select_from(models.class_subject_module)
                .join(
                    models.ClassSubjectLink,
                    (
                        models.ClassSubjectLink.id
                        == models.class_subject_module.c.class_subject_link_id
                    )
                    & (models.ClassSubjectLink.organization_id == org_id),
                )
                .join(
                    models.Module,
                    (models.Module.id == models.class_subject_module.c.module_id)
                    & (models.Module.organization_id == org_id),
                )
                .where(models.class_subject_module.c.organization_id == org_id)
            )
        ).all()
        req_map = {(r[0], r[1], r[2]): int(r[3]) for r in req_rows}
        above_req = sum(
            1 for cid, sid, mid, mins in credited_rows if int(mins) > req_map[(cid, sid, mid)]
        )
        _require(above_req == 0, f"Opening hours credited above required in {above_req} modules")

        await bulk_import_service.validate(db, oh_request, org_id)
        oh_commit2 = await bulk_import_service.commit_import(db, oh_request, org_id, actor)
        await db.commit()
        _require(
            oh_commit2.created_counts["opening_hours"] == 0,
            "Opening hours re-commit not idempotent",
        )

    metrics = {
        "opening_hours_cutoff_date": effective_cutoff.isoformat() if effective_cutoff else None,
        "opening_hours_matched_rows": matched_rows,
        "opening_hours_matched_hours": matched_hours,
        "opening_hours_credited_hours": int(total_credited_min or 0) / 60,
        "opening_hours_modules_above_required": above_req,
        "opening_hours_changed_rows": int(oh_commit.created_counts["opening_hours"]),
    }
    timings = {
        "opening_hours_template_s": tpl_s,
        "opening_hours_validate_s": oh_val_s,
        "opening_hours_commit_s": oh_commit_s,
    }
    return metrics, timings, matched_given_hours, unmatched_given_hours


async def _verify_four_week_settlement(
    bootstrap_factory: Any,
    session_factory: Any,
    cal_spec: CalendarSpec,
) -> tuple[dict[str, Any], dict[str, float]]:
    from sqlalchemy import select

    from app import models, schemas
    from app.db.tenant import set_async_tenant_context
    from app.scheduler.domain.candidate import SchedulingStrategy
    from app.scheduler.infrastructure import occurrences as occurrences_v1
    from app.scheduler.infrastructure import operations
    from app.scheduler.infrastructure.curriculum import sync_curricular_projection
    from app.scheduler.infrastructure.models import (
        CurricularAssignment,
        SchedulerLessonLogV1,
        SchedulerLessonSliceV1,
        SchedulerLessonV1,
        SchedulerVersionV1,
    )
    from app.scheduler.infrastructure.planned_credit import settle_past_lessons
    from app.scheduler.infrastructure.snapshot import load_snapshot
    from app.services import dashboard_service, settings_service

    org_id, _, membership_id, _ = await _create_org_and_founder(
        bootstrap_factory,
        session_factory,
        org_name="Escola Aceitacao 4W",
        clerk_org_id=f"org_4w_{uuid4().hex[:8]}",
        clerk_user_id=f"user_4w_{uuid4().hex[:8]}",
        email=f"admin.4w.{uuid4().hex[:8]}@example.invalid",
    )

    start_date = cal_spec.school_start_date
    days_to_monday = (7 - start_date.weekday()) % 7
    first_monday = start_date + timedelta(days=days_to_monday or 7)
    approved_at = datetime.combine(start_date + timedelta(days=1), time(9, 0), tzinfo=UTC)

    async with session_factory() as db:
        await set_async_tenant_context(db, org_id)
        org = await db.get(models.Organization, org_id)
        org.first_real_schedule_approved_at = approved_at

        await settings_service.upsert_settings(
            db,
            org_id,
            schemas.OrganizationSettingsUpsert(
                school_start_date=cal_spec.school_start_date,
                school_hard_end_date=cal_spec.school_hard_end_date,
                preferred_end_date=cal_spec.preferred_end_date,
                repair_stability_window_days=14,
                automatic_holidays_enabled=False,
                lesson_logs_enabled=False,
                lesson_approval_enabled=False,
            ),
            changed_by_membership_id=membership_id,
        )
        await settings_service.save_and_regenerate_grid(
            db,
            org_id,
            schemas.GridConfigurationCommand(
                grid_settings=schemas.OrganizationGridSettingsUpsert(
                    lunch_window_start=time(12, 30),
                    lunch_window_end=time(14, 30),
                    lunch_min_duration_minutes=60,
                ),
                timeslots=schemas.TimeslotBulkCreate(
                    days_of_week=[0, 1, 2, 3, 4],
                    start_time=time(9, 0),
                    end_time=time(17, 0),
                    slot_duration_minutes=60,
                    break_duration_minutes=0,
                    break_overrides=[],
                ),
            ),
            changed_by_membership_id=membership_id,
        )
        normal_rt_id = await db.scalar(
            select(models.SchoolRoomType.id).where(
                models.SchoolRoomType.organization_id == org_id,
                models.SchoolRoomType.is_normal.is_(True),
            )
        )
        building_id = await db.scalar(
            select(models.SchoolBuilding.id)
            .where(models.SchoolBuilding.organization_id == org_id)
            .order_by(models.SchoolBuilding.sort_order, models.SchoolBuilding.id)
            .limit(1)
        )
        if building_id is None:
            default_building = models.SchoolBuilding(
                organization_id=org_id,
                name="Edifício 1",
                code="E1",
                has_own_grid=True,
                sort_order=0,
            )
            db.add(default_building)
            await db.flush()
            building_id = default_building.id
        room = models.Room(
            name="Sala 1",
            capacity=30,
            organization_id=org_id,
            room_type_id=normal_rt_id,
            building_id=building_id,
        )
        course = models.Course(name="Curso 4W", abbreviation="C4W", organization_id=org_id)
        subj = models.Subject(
            name="Disciplina 4W", organization_id=org_id, room_type_id=normal_rt_id
        )
        db.add_all((room, course, subj))
        await db.flush()

        cls = models.Class(
            name="10C4W",
            size=20,
            start_year=start_date.year,
            end_year=start_date.year + 3,
            grade_level=10,
            course_id=course.id,
            organization_id=org_id,
            building_id=building_id,
        )
        mod = models.Module(
            organization_id=org_id,
            subject_id=subj.id,
            name="M1",
            code="M1",
            required_minutes=30 * 60,
            order=0,
        )
        t_member = models.OrganizationMembership(
            organization_id=org_id,
            account_id=None,
            organization_display_name="Docente 4W",
            lifecycle_status=models.MembershipLifecycleStatus.active,
            access_status=models.MembershipAccessStatus.none,
            teacher_access_mode=models.TeacherAccessMode.scheduler_only,
            can_admin=False,
            can_teach=True,
        )
        db.add_all((cls, mod, t_member))
        await db.flush()

        teacher = models.Teacher(
            organization_id=org_id,
            organization_membership_id=t_member.id,
            process_number="P4W01",
        )
        db.add(teacher)
        await db.flush()

        link = models.ClassSubjectLink(
            organization_id=org_id,
            class_id=cls.id,
            subject_id=subj.id,
            grade_level=10,
            teacher_id=teacher.id,
        )
        db.add(link)
        await db.flush()
        await db.execute(
            models.class_subject_module.insert().values(
                organization_id=org_id,
                class_subject_link_id=link.id,
                module_id=mod.id,
                required_minutes=30 * 60,
                order=0,
            )
        )
        year = await db.scalar(
            select(models.SchedulerSchoolYear).where(
                models.SchedulerSchoolYear.organization_id == org_id,
                models.SchedulerSchoolYear.is_active.is_(True),
            )
        )
        await sync_curricular_projection(db, org_id, year, keys=[(cls.id, subj.id)])
        await db.flush()

        assign = await db.scalar(
            select(CurricularAssignment).where(
                CurricularAssignment.organization_id == org_id,
                CurricularAssignment.class_id == cls.id,
            )
        )
        ver = SchedulerVersionV1(
            organization_id=org_id,
            school_year_id=year.id,
            origin="generation:accept",
            status="ACTIVE",
            snapshot_digest="a" * 64,
            created_at=approved_at,
            approved_at=approved_at,
        )
        db.add(ver)
        await db.flush()
        state = await db.scalar(
            select(models.SchedulerSchoolYearState).where(
                models.SchedulerSchoolYearState.organization_id == org_id,
                models.SchedulerSchoolYearState.school_year_id == year.id,
            )
        )
        state.active_schedule_version_id = str(ver.id)
        state.school_year_publication_state = models.SchoolYearPublicationState.PUBLISHED
        await db.flush()

        lessons: list[SchedulerLessonV1] = []
        for week in range(5):
            for offset in range(5):
                day = first_monday + timedelta(days=week * 7 + offset)
                s_dt = datetime.combine(day, time(9, 0), tzinfo=UTC)
                lesson = SchedulerLessonV1(
                    organization_id=org_id,
                    school_year_id=year.id,
                    version_id=ver.id,
                    assignment_id=assign.id,
                    teacher_id=teacher.id,
                    teaching_unit_key=f"A:{assign.id}",
                    stable_key=str(week * 5 + offset + 1),
                    room_id=room.id,
                    school_date=day,
                    starts_at=s_dt,
                    ends_at=s_dt + timedelta(minutes=60),
                    credit_minutes=60,
                    physical_minutes=60,
                )
                db.add(lesson)
                lessons.append(lesson)
        await db.flush()
        for lesson in lessons:
            db.add(
                SchedulerLessonSliceV1(
                    organization_id=org_id,
                    school_year_id=year.id,
                    lesson_id=lesson.id,
                    module_id=mod.id,
                    offset_minutes=0,
                    minutes=60,
                )
            )
        await db.flush()

        absent_lesson = lessons[19]
        await settle_past_lessons(db, org_id, year, absent_lesson.ends_at - timedelta(minutes=1))
        await db.commit()
        await set_async_tenant_context(db, org_id)

        await operations.record_lesson_log(
            db,
            org_id,
            membership_id=membership_id,
            lesson_id=absent_lesson.id,
            status="OCCURRENCE",
            summary="Falta de docente.",
            notes=None,
            now_utc=absent_lesson.ends_at,
            planning_relevant=True,
            requires_approval=False,
            enforce_switches=True,
        )
        log_abs = await db.scalar(
            select(SchedulerLessonLogV1).where(SchedulerLessonLogV1.lesson_id == absent_lesson.id)
        )
        occ = await occurrences_v1.get_occurrence(db, org_id, log_abs.id, absent_lesson.ends_at)
        await occurrences_v1.update_occurrence(
            db,
            org_id,
            log_abs.id,
            schemas.LessonOccurrenceUpdate(
                status=models.LessonOccurrenceStatus.GAP, version=occ["version"]
            ),
            decided_by_membership_id=membership_id,
            now_utc=absent_lesson.ends_at,
        )
        await db.commit()
        await set_async_tenant_context(db, org_id)

        now_4w = datetime.combine(first_monday + timedelta(weeks=4), time(0, 0), tzinfo=UTC)
        t0 = perf_counter()
        await settle_past_lessons(db, org_id, year, now_4w)
        await db.commit()
        await set_async_tenant_context(db, org_id)
        settle_4w_s = perf_counter() - t0

        prog_map = await operations.class_progress_map(db, org_id, cls.id)
        dash = await dashboard_service.get_dashboard_summary(db, org_id)
        snap_bundle = await load_snapshot(
            db,
            org_id,
            strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
            now_utc=now_4w,
            school_year_id=year.id,
        )

        map_given_min, map_debt_min = prog_map[mod.id]
        dash_given_hours = float(dash.class_progress[0].completed_hours)
        dash_debt_hours = float(dash.debts.total_hours_owed)
        snap_given_min = sum(
            m for by_mod in snap_bundle.snapshot.executed_minutes.values() for m in by_mod.values()
        )
        snap_debt_min = sum(snap_bundle.snapshot.open_debt_minutes.values())

        _require(
            map_given_min == 19 * 60 == snap_given_min,
            f"Given minutes mismatch: map={map_given_min}, snap={snap_given_min}",
        )
        _require(dash_given_hours == 19.0, f"Dashboard given hours mismatch: {dash_given_hours}")
        _require(
            map_debt_min == 60 == snap_debt_min,
            f"Debt minutes mismatch: map={map_debt_min}, snap={snap_debt_min}",
        )
        _require(dash_debt_hours == 1.0, f"Dashboard debt hours mismatch: {dash_debt_hours}")

        now_5w = datetime.combine(first_monday + timedelta(weeks=5), time(0, 0), tzinfo=UTC)
        t0 = perf_counter()
        await settle_past_lessons(db, org_id, year, now_5w)
        await db.commit()
        settle_5w_s = perf_counter() - t0
        _require(settle_4w_s < 30.0, f"4-week settlement took {settle_4w_s:.2f}s (>= 30.0s)")
        _require(settle_5w_s < 30.0, f"5-week settlement took {settle_5w_s:.2f}s (>= 30.0s)")

    return (
        {
            "settlement_4w_given_hours": map_given_min / 60,
            "settlement_4w_debt_hours": map_debt_min / 60,
        },
        {"settlement_4w_s": settle_4w_s, "settlement_5w_s": settle_5w_s},
    )


@dataclass
class _LoadedSchool:
    org_id: int
    membership_id: int
    actor: Any
    session_factory: Any
    bootstrap_factory: Any
    engine: Any
    bootstrap_engine: Any
    sources_dir: Path
    output_dir: Path
    cfg: dict[str, Any]
    cal_spec: CalendarSpec
    metrics: dict[str, Any]
    timings: dict[str, float]
    dsd_minutes_by_class: dict[str, int]
    given_minutes_by_class: dict[str, float]
    opening_hours_unmatched_keys: int
    opening_hours_unmatched_hours: float


async def _dsd_minutes_by_class(session_factory: Any, org_id: int) -> dict[str, int]:
    from sqlalchemy import func, select

    from app import models
    from app.db.tenant import set_async_tenant_context

    async with session_factory() as db:
        await set_async_tenant_context(db, org_id)
        rows = (
            await db.execute(
                select(
                    models.Class.name,
                    func.coalesce(
                        models.class_subject_module.c.required_minutes,
                        models.Module.required_minutes,
                    ),
                )
                .select_from(models.class_subject_module)
                .join(
                    models.ClassSubjectLink,
                    (
                        models.ClassSubjectLink.id
                        == models.class_subject_module.c.class_subject_link_id
                    )
                    & (models.ClassSubjectLink.organization_id == org_id),
                )
                .join(
                    models.Class,
                    (models.Class.id == models.ClassSubjectLink.class_id)
                    & (models.Class.organization_id == org_id),
                )
                .join(
                    models.Module,
                    (models.Module.id == models.class_subject_module.c.module_id)
                    & (models.Module.organization_id == org_id),
                )
                .where(models.class_subject_module.c.organization_id == org_id)
            )
        ).all()
    return fold_dsd_minutes_by_class([(row[0], row[1]) for row in rows])


async def _retype_sala_rooms_to_normal(loaded: _LoadedSchool) -> int:
    """Move the active ``Sala`` room type to the school's Normal type via the merge service."""
    from sqlalchemy import select

    from app import models, schemas
    from app.db.tenant import set_async_tenant_context
    from app.services import room_type_service

    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, loaded.org_id)
        types = (
            await db.execute(
                select(
                    models.SchoolRoomType.id,
                    models.SchoolRoomType.name,
                    models.SchoolRoomType.is_normal,
                ).where(
                    models.SchoolRoomType.organization_id == loaded.org_id,
                    models.SchoolRoomType.is_archived.is_(False),
                )
            )
        ).all()
        normal_id = next((row.id for row in types if row.is_normal), None)
        _require(normal_id is not None, "The school has no active Normal room type.")
        source_ids = [
            room_type_id
            for room_type_id in select_room_types_to_merge([(row.id, row.name) for row in types])
            if room_type_id != normal_id
        ]
        moved_rooms = 0
        for source_id in source_ids:
            result = await room_type_service.merge_room_type(
                db,
                source_id,
                schemas.RoomTypeMerge(target_id=normal_id),
                loaded.org_id,
                changed_by_membership_id=loaded.membership_id,
            )
            moved_rooms += result.moved_rooms
        await db.commit()
    return moved_rooms


async def _load_school(config: argparse.Namespace, *, label: str, prefix: str) -> _LoadedSchool:
    """Load the school through the phase 1 pipeline and return the live DB factories."""
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    database_url = os.environ.get("DATABASE_URL")
    bootstrap_url = os.environ.get("BOOTSTRAP_DATABASE_URL")
    if not database_url or not bootstrap_url:
        raise RuntimeError("Both DATABASE_URL and BOOTSTRAP_DATABASE_URL must be set.")
    validate_acceptance_database_urls(database_url, bootstrap_url)

    sources_dir = resolve_sources_dir(config.handover_dir)
    output_dir: Path = config.output_dir
    output_dir.mkdir(parents=True, exist_ok=True)

    cfg = json.loads((sources_dir / "Configuracao_operacional.json").read_text(encoding="utf-8"))
    cal_spec = extract_calendar_spec(sources_dir / "Calendario.xlsx")

    engine = create_async_engine(database_url, poolclass=NullPool, echo=False)
    bootstrap_engine = create_async_engine(bootstrap_url, poolclass=NullPool, echo=False)
    session_factory = async_sessionmaker(
        bind=engine, class_=AsyncSession, expire_on_commit=False, autoflush=False
    )
    bootstrap_factory = async_sessionmaker(
        bind=bootstrap_engine, class_=AsyncSession, expire_on_commit=False, autoflush=False
    )

    try:
        org_id, _, membership_id, actor = await _create_org_and_founder(
            bootstrap_factory,
            session_factory,
            org_name=f"Escola Aceitacao {label}",
            clerk_org_id=f"org_{prefix}_{uuid4().hex[:8]}",
            clerk_user_id=f"user_{prefix}_{uuid4().hex[:8]}",
            email=f"admin.{prefix}.{uuid4().hex[:8]}@example.invalid",
        )
        timeslots_count = await _configure_calendar(
            session_factory, org_id, membership_id, cal_spec
        )
        room_metrics = await _import_rooms(session_factory, org_id, actor, cfg["salas"], output_dir)
        dsd_metrics, dsd_timings = await _import_dsd_and_verify_invariants(
            session_factory, org_id, membership_id, actor, sources_dir, cfg, cal_spec, output_dir
        )
        oh_metrics, oh_timings, given_hours, unmatched_given_hours = await _import_opening_hours(
            session_factory, org_id, actor, sources_dir, config.cutoff_date, output_dir
        )
        dsd_minutes_by_class = await _dsd_minutes_by_class(session_factory, org_id)
    except BaseException:
        await engine.dispose()
        await bootstrap_engine.dispose()
        raise

    given_minutes_by_class: dict[str, float] = {
        class_name: 0.0 for class_name in dsd_minutes_by_class
    }
    for (class_name, _subject, _module), hours in given_hours.items():
        given_minutes_by_class[class_name] = (
            given_minutes_by_class.get(class_name, 0.0) + hours * 60.0
        )

    metrics = {
        "timeslots_generated": timeslots_count,
        "calendar_breaks": len(cal_spec.breaks),
        "calendar_general_holidays": len(cal_spec.general_holidays),
        **room_metrics,
        **dsd_metrics,
        **oh_metrics,
    }
    return _LoadedSchool(
        org_id=org_id,
        membership_id=membership_id,
        actor=actor,
        session_factory=session_factory,
        bootstrap_factory=bootstrap_factory,
        engine=engine,
        bootstrap_engine=bootstrap_engine,
        sources_dir=sources_dir,
        output_dir=output_dir,
        cfg=cfg,
        cal_spec=cal_spec,
        metrics=metrics,
        timings={**dsd_timings, **oh_timings},
        dsd_minutes_by_class=dsd_minutes_by_class,
        given_minutes_by_class=dict(given_minutes_by_class),
        opening_hours_unmatched_keys=len(unmatched_given_hours),
        opening_hours_unmatched_hours=float(sum(unmatched_given_hours.values())),
    )


async def run_phase_1(config: argparse.Namespace) -> dict[str, Any]:
    """Run Phase 1 handover acceptance checks against a real PostgreSQL instance."""
    loaded = await _load_school(config, label="P1", prefix="p1")
    try:
        settle_metrics, settle_timings = await _verify_four_week_settlement(
            loaded.bootstrap_factory, loaded.session_factory, loaded.cal_spec
        )
    finally:
        await loaded.engine.dispose()
        await loaded.bootstrap_engine.dispose()

    metrics: dict[str, Any] = {**loaded.metrics, **settle_metrics}
    timings: dict[str, float] = {**loaded.timings, **settle_timings}
    report = {"phase": config.phase, "metrics": metrics, "timings_s": timings}
    report_path = loaded.output_dir / f"acceptance-phase-{config.phase}.json"
    report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    if config.expected_json is not None:
        expected = json.loads(config.expected_json.read_text(encoding="utf-8"))
        mismatches = verify_expected_metrics(metrics, expected)
        if mismatches:
            raise AssertionError("Expected metrics mismatch:\n" + "\n".join(mismatches))

    return report


async def _set_generation_dates(
    loaded: _LoadedSchool, config: argparse.Namespace
) -> dict[str, str]:
    from sqlalchemy import select

    from app import models
    from app.db.tenant import set_async_tenant_context

    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, loaded.org_id)
        year = await db.scalar(
            select(models.SchedulerSchoolYear).where(
                models.SchedulerSchoolYear.organization_id == loaded.org_id,
                models.SchedulerSchoolYear.is_active.is_(True),
            )
        )
        _require(year is not None, "Active school year is not configured.")
        start_date, preferred_end, hard_end = resolve_generation_dates(
            start=config.generation_start,
            preferred_end=config.preferred_end,
            hard_end=config.hard_end,
            existing_start=year.start_date,
            existing_preferred_end=year.preferred_end_date,
            existing_hard_end=year.hard_end_date,
        )
        # No production setter exists for the year bounds; only the preferred date has one.
        # Clamp the stored preferred end so the same flush respects the date-order check.
        if year.preferred_end_date is not None:
            year.preferred_end_date = clamp_preferred_end(
                year.preferred_end_date, start_date, hard_end
            )
        year.start_date = start_date
        year.hard_end_date = hard_end
        await db.flush()
        from app.scheduler.infrastructure.progress import configure_school_year

        await configure_school_year(db, loaded.org_id, year.id, preferred_end_date=preferred_end)
        await db.commit()
    return {
        "generation_start": start_date.isoformat(),
        "preferred_end_date": preferred_end.isoformat(),
        "hard_end_date": hard_end.isoformat(),
    }


async def _enqueue_generation(loaded: _LoadedSchool, *, idempotency_key: str) -> int:
    """Queue one generation job and return its id."""
    from app.db.tenant import set_async_tenant_context
    from app.scheduler.infrastructure.jobs import enqueue_generation
    from app.scheduler.infrastructure.snapshot import SnapshotConfigurationError

    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, loaded.org_id)
        try:
            queued = await enqueue_generation(
                db,
                loaded.org_id,
                idempotency_key=idempotency_key,
                requested_by_membership_id=loaded.membership_id,
                now_utc=datetime.now(UTC),
            )
        except SnapshotConfigurationError as exc:
            raise RuntimeError(summarize_snapshot_error(exc.code, exc.public_context)) from exc
        await db.commit()
        return int(queued.job.id)


async def _run_worker_job(loaded: _LoadedSchool, job_id: int) -> dict[str, Any]:
    """Run the queued job in-process through the worker entry point and report its result."""
    from sqlalchemy import select

    from app import scheduler_v1_worker as worker
    from app.db.tenant import set_async_tenant_context
    from app.scheduler.infrastructure.models import SchedulerJobV1, SchedulerProposalV1

    previous_session_local = worker.SessionLocal
    previous_engine_async = worker.engine_async
    worker.SessionLocal = loaded.session_factory
    worker.engine_async = loaded.engine
    peak_before_mib = peak_memory_mib()
    started = perf_counter()
    try:
        result = await worker.process_next_jobs()
    finally:
        worker.SessionLocal = previous_session_local
        worker.engine_async = previous_engine_async
    elapsed = perf_counter() - started
    peak_after_mib = peak_memory_mib()

    processed = list(result.get("processed", []))
    entry = next((item for item in processed if item.get("job_id") == job_id), None)
    _require(result.get("status") == "ok", f"Worker did not run generation: {result}")
    _require(entry is not None, f"Generation job {job_id} was not processed: {result}")
    _require(
        entry.get("status") == "SUCCEEDED",
        f"Generation job {job_id} did not succeed: {entry}",
    )

    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, loaded.org_id)
        job = await db.get(SchedulerJobV1, job_id)
        proposal = await db.scalar(
            select(SchedulerProposalV1).where(
                SchedulerProposalV1.organization_id == loaded.org_id,
                SchedulerProposalV1.job_id == job_id,
            )
        )
    _require(job is not None and proposal is not None, f"Job/proposal missing for job {job_id}")
    return {
        "job_id": job_id,
        "status": job.status,
        "result_code": job.result_code,
        "strategy": job.strategy,
        "proposal_id": int(proposal.id),
        "version_id": int(proposal.version_id),
        "seconds": elapsed,
        "peak_before_mib": peak_before_mib,
        "peak_after_mib": peak_after_mib,
    }


async def _run_generation(loaded: _LoadedSchool, *, idempotency_key: str) -> dict[str, Any]:
    """Enqueue and run one generation through the worker entry point, in-process."""
    job_id = await _enqueue_generation(loaded, idempotency_key=idempotency_key)
    return await _run_worker_job(loaded, job_id)


async def _proposal_metrics(loaded: _LoadedSchool, *, version_id: int) -> dict[str, Any]:
    from sqlalchemy import select

    from app.db.tenant import set_async_tenant_context
    from app.scheduler.infrastructure.models import (
        CurricularAssignment,
        SchedulerLessonV1,
        SchedulerVersionUnplacedV1,
    )

    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, loaded.org_id)
        assignment_class = {
            row.id: row.class_id
            for row in (
                await db.scalars(
                    select(CurricularAssignment).where(
                        CurricularAssignment.organization_id == loaded.org_id
                    )
                )
            ).all()
        }
        lesson_assignments = (
            await db.scalars(
                select(SchedulerLessonV1.assignment_id)
                .where(
                    SchedulerLessonV1.organization_id == loaded.org_id,
                    SchedulerLessonV1.version_id == version_id,
                )
                .distinct()
            )
        ).all()
        unplaced_rows = (
            await db.scalars(
                select(SchedulerVersionUnplacedV1).where(
                    SchedulerVersionUnplacedV1.organization_id == loaded.org_id,
                    SchedulerVersionUnplacedV1.version_id == version_id,
                )
            )
        ).all()

    classes_with_lessons = sorted(
        {
            assignment_class[assignment_id]
            for assignment_id in lesson_assignments
            if assignment_id in assignment_class
        }
    )
    unplaced = summarize_unplaced(
        [
            {
                "class_id": assignment_class.get(row.assignment_id),
                "unplaced_minutes": row.unplaced_minutes,
                "cause_code": row.cause_code,
                "teaching_unit_key": row.teaching_unit_key,
                "module_id": row.module_id,
            }
            for row in unplaced_rows
        ]
    )
    return {
        "version_id": version_id,
        "classes_with_lessons": len(classes_with_lessons),
        "unplaced": unplaced,
    }


async def _approve_proposal(loaded: _LoadedSchool, proposal_id: int) -> dict[str, Any]:
    from app.db.tenant import set_async_tenant_context
    from app.scheduler.infrastructure.proposals import approve_proposal

    started = perf_counter()
    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, loaded.org_id)
        approval = await approve_proposal(
            db,
            organization_id=loaded.org_id,
            proposal_id=proposal_id,
            decided_by_membership_id=loaded.membership_id,
            now_utc=datetime.now(UTC),
        )
        await db.commit()
    return {
        "active_version_id": int(approval.active_version_id),
        "seconds": perf_counter() - started,
    }


async def _read_progression(loaded: _LoadedSchool) -> tuple[Any, float]:
    from app.db.tenant import set_async_tenant_context
    from app.services import progression_service

    started = perf_counter()
    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, loaded.org_id)
        progression = await progression_service.get_progression(db, loaded.org_id)
    return progression, perf_counter() - started


async def _unplaced_class_ids(loaded: _LoadedSchool, *, version_id: int) -> list[int]:
    from sqlalchemy import select

    from app.db.tenant import set_async_tenant_context
    from app.scheduler.infrastructure.models import (
        CurricularAssignment,
        SchedulerVersionUnplacedV1,
    )

    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, loaded.org_id)
        assignment_class = {
            row.id: row.class_id
            for row in (
                await db.scalars(
                    select(CurricularAssignment).where(
                        CurricularAssignment.organization_id == loaded.org_id
                    )
                )
            ).all()
        }
        assignment_ids = (
            await db.scalars(
                select(SchedulerVersionUnplacedV1.assignment_id).where(
                    SchedulerVersionUnplacedV1.organization_id == loaded.org_id,
                    SchedulerVersionUnplacedV1.version_id == version_id,
                    SchedulerVersionUnplacedV1.unplaced_minutes > 0,
                )
            )
        ).all()
    return sorted({assignment_class[aid] for aid in assignment_ids if aid in assignment_class})


async def _authorize_classes(loaded: _LoadedSchool, class_ids: Sequence[int]) -> None:
    from app.db.tenant import set_async_tenant_context
    from app.services import scheduler_deadline_authorization_service

    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, loaded.org_id)
        await scheduler_deadline_authorization_service.grant_authorizations(
            db,
            loaded.org_id,
            list(class_ids),
            authorized_by_membership_id=loaded.membership_id,
        )
        await db.commit()


async def _load_expected_teacher_map(
    loaded: _LoadedSchool, *, only_teacher_id: int | None = None
) -> dict[tuple[int, int], int]:
    from sqlalchemy import select

    from app import models
    from app.db.tenant import set_async_tenant_context
    from app.scheduler.infrastructure.models import CurricularAssignment

    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, loaded.org_id)
        year_id = await db.scalar(
            select(models.SchedulerSchoolYear.id).where(
                models.SchedulerSchoolYear.organization_id == loaded.org_id,
                models.SchedulerSchoolYear.is_active.is_(True),
            )
        )
        expected_rows = (
            await db.execute(
                select(
                    CurricularAssignment.id,
                    models.class_subject_module.c.module_id,
                    models.class_subject_module.c.teacher_id,
                    models.ClassSubjectLink.teacher_id,
                )
                .select_from(CurricularAssignment)
                .join(
                    models.ClassSubjectLink,
                    (models.ClassSubjectLink.organization_id == loaded.org_id)
                    & (models.ClassSubjectLink.class_id == CurricularAssignment.class_id)
                    & (models.ClassSubjectLink.subject_id == CurricularAssignment.subject_id),
                )
                .join(
                    models.class_subject_module,
                    (models.class_subject_module.c.organization_id == loaded.org_id)
                    & (
                        models.class_subject_module.c.class_subject_link_id
                        == models.ClassSubjectLink.id
                    ),
                )
                .where(
                    CurricularAssignment.organization_id == loaded.org_id,
                    CurricularAssignment.school_year_id == year_id,
                )
            )
        ).all()
    expected: dict[tuple[int, int], int] = {}
    for assignment_id, module_id, module_teacher, link_teacher in expected_rows:
        teacher_id = module_teacher if module_teacher is not None else link_teacher
        if teacher_id is not None:
            expected[(int(assignment_id), int(module_id))] = int(teacher_id)
    if only_teacher_id is not None:
        expected = {
            key: teacher_id for key, teacher_id in expected.items() if teacher_id == only_teacher_id
        }
    return expected


async def _lesson_teacher_check(
    loaded: _LoadedSchool, *, version_id: int, only_teacher_id: int | None = None
) -> dict[str, Any]:
    from sqlalchemy import select

    from app.db.tenant import set_async_tenant_context
    from app.scheduler.infrastructure.models import SchedulerLessonSliceV1, SchedulerLessonV1

    expected = await _load_expected_teacher_map(loaded, only_teacher_id=only_teacher_id)
    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, loaded.org_id)
        lesson_rows = (
            await db.execute(
                select(
                    SchedulerLessonV1.teacher_id,
                    SchedulerLessonV1.assignment_id,
                    SchedulerLessonSliceV1.module_id,
                )
                .join(
                    SchedulerLessonSliceV1,
                    (SchedulerLessonSliceV1.lesson_id == SchedulerLessonV1.id)
                    & (SchedulerLessonSliceV1.organization_id == loaded.org_id)
                    & (SchedulerLessonSliceV1.school_year_id == SchedulerLessonV1.school_year_id),
                )
                .where(
                    SchedulerLessonV1.organization_id == loaded.org_id,
                    SchedulerLessonV1.version_id == version_id,
                )
            )
        ).all()

    lessons = [
        {
            "teacher_id": int(teacher_id),
            "assignment_id": int(assignment_id),
            "module_id": int(module_id),
        }
        for teacher_id, assignment_id, module_id in lesson_rows
    ]
    if only_teacher_id is not None:
        lessons = [
            lesson
            for lesson in lessons
            if (lesson["assignment_id"], lesson["module_id"]) in expected
        ]
    return check_lesson_teachers(lessons, expected)


async def _unplaced_rows_for_teacher(
    loaded: _LoadedSchool, *, version_id: int, teacher_id: int
) -> list[dict[str, Any]]:
    from sqlalchemy import select

    from app.db.tenant import set_async_tenant_context
    from app.scheduler.infrastructure.models import SchedulerVersionUnplacedV1

    expected = await _load_expected_teacher_map(loaded, only_teacher_id=teacher_id)
    keys = set(expected)
    if not keys:
        return []
    assignment_ids = sorted({assignment_id for assignment_id, _ in keys})
    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, loaded.org_id)
        rows = (
            await db.execute(
                select(
                    SchedulerVersionUnplacedV1.assignment_id,
                    SchedulerVersionUnplacedV1.module_id,
                    SchedulerVersionUnplacedV1.unplaced_minutes,
                    SchedulerVersionUnplacedV1.cause_code,
                ).where(
                    SchedulerVersionUnplacedV1.organization_id == loaded.org_id,
                    SchedulerVersionUnplacedV1.version_id == version_id,
                    SchedulerVersionUnplacedV1.assignment_id.in_(assignment_ids),
                )
            )
        ).all()
    return [
        {
            "assignment_id": int(assignment_id),
            "module_id": int(module_id),
            "unplaced_minutes": int(minutes),
            "cause_code": cause_code,
        }
        for assignment_id, module_id, minutes, cause_code in rows
        if (int(assignment_id), int(module_id)) in keys
    ]


async def _apply_teacher_blackout(
    loaded: _LoadedSchool, *, teacher_id: int, remaining_minutes: float, weeks_left: float
) -> dict[str, Any]:
    from app import schemas
    from app.db.tenant import set_async_tenant_context
    from app.scheduler.domain.availability_marks import LESSONS_SCORE
    from app.services import grid_version_service, teacher_service

    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, loaded.org_id)
        today = await grid_version_service.school_today(db, loaded.org_id)
        grid = await grid_version_service.resolve_grid(db, loaded.org_id, today)
        slot_rows = [
            {
                "slot_id": slot.id,
                "day_of_week": slot.day_of_week,
                "minutes": int(
                    (
                        datetime.combine(date.min, slot.end_time)
                        - datetime.combine(date.min, slot.start_time)
                    ).total_seconds()
                    // 60
                ),
            }
            for slot in grid.blocks
        ]
        _require(bool(slot_rows), "No visible grid slots to restrict teacher availability.")
        plan = plan_teacher_blackout(
            slot_rows, remaining_minutes=remaining_minutes, weeks_left=weeks_left
        )
        blackout_days = set(plan["blackout_days"])
        availability = schemas.TeacherAvailabilityWrite(
            slots=[
                {"timeslot_id": row["slot_id"], "score": LESSONS_SCORE}
                for row in slot_rows
                if row["day_of_week"] not in blackout_days
            ]
        )
        await teacher_service.set_teacher_availability(
            db,
            teacher_id,
            availability,
            loaded.org_id,
            changed_by_membership_id=loaded.membership_id,
            on_date=today,
        )
        await db.commit()
    return plan


def _pick_trial_teacher(teachers: Sequence[Any]) -> Any:
    candidates = [
        row
        for row in teachers
        if _field(row, "required_weekly_hours") is not None
        and float(_field(row, "required_weekly_hours") or 0.0) > 0
        and int(_field(row, "remaining_minutes") or 0) > 0
    ]
    _require(bool(candidates), "No active teacher with remaining demand for HO-03 trial 3.")
    return max(
        candidates,
        key=lambda row: (
            float(_field(row, "required_weekly_hours") or 0.0),
            int(_field(row, "remaining_minutes") or 0),
        ),
    )


async def _run_phase_2_checks(
    loaded: _LoadedSchool,
    config: argparse.Namespace,
    metrics: dict[str, Any],
    timings: dict[str, float],
    memory: dict[str, float],
    progress: dict[str, str],
) -> dict[str, Any]:
    phase_started = perf_counter()

    progress["step"] = "set_generation_dates"
    metrics["generation_dates"] = await _set_generation_dates(loaded, config)
    metrics["opening_hours_unmatched_keys"] = loaded.opening_hours_unmatched_keys
    metrics["opening_hours_unmatched_hours"] = loaded.opening_hours_unmatched_hours

    progress["step"] = "retype_sala_rooms_to_normal"
    rooms_retyped = await _retype_sala_rooms_to_normal(loaded)
    metrics["rooms_retyped_to_normal"] = rooms_retyped

    progress["step"] = "progression_hours_cross_check"
    early_progression, _ = await _read_progression(loaded)
    early_cross_check = cross_check_progression_hours(
        early_progression.classes,
        loaded.dsd_minutes_by_class,
        loaded.given_minutes_by_class,
    )
    metrics["dsd_sumarios_cross_check"] = early_cross_check
    metrics["dsd_sumarios_mismatches"] = early_cross_check["mismatch_count"]
    _require(
        early_cross_check["mismatch_count"] == 0,
        f"Progression hours mismatch DSD/Sumarios: {early_cross_check['mismatches'][:5]}",
    )

    progress["step"] = "round_1_generation"
    round_1_job = await _run_generation(loaded, idempotency_key="phase2-round-1")
    timings["generation_round_1_s"] = round_1_job["seconds"]
    memory["round_1_peak_before_mib"] = round_1_job["peak_before_mib"]
    memory["round_1_peak_after_mib"] = round_1_job["peak_after_mib"]
    progress["step"] = "round_1_proposal_metrics"
    round_1_metrics = await _proposal_metrics(loaded, version_id=round_1_job["version_id"])
    round_1_metrics.update(
        {
            "status": round_1_job["status"],
            "result_code": round_1_job["result_code"],
            "strategy": round_1_job["strategy"],
        }
    )
    metrics["round_1"] = round_1_metrics
    metrics["round_1_result_code"] = round_1_job["result_code"]
    metrics["round_1_classes_with_lessons"] = round_1_metrics["classes_with_lessons"]
    metrics["round_1_unplaced_minutes"] = round_1_metrics["unplaced"]["total_minutes"]
    metrics["round_1_classes_with_unplaced"] = round_1_metrics["unplaced"]["classes_with_unplaced"]

    progress["step"] = "round_1_approval"
    approval_1 = await _approve_proposal(loaded, round_1_job["proposal_id"])
    timings["approval_round_1_s"] = approval_1["seconds"]
    active_version_id = approval_1["active_version_id"]

    progress["step"] = "round_1_progression"
    progression, progression_s = await _read_progression(loaded)
    timings["progression_1_s"] = progression_s
    risk_1 = summarize_progression_risk(progression)
    metrics["progression_after_round_1"] = risk_1
    metrics["progression_risk_after_round_1"] = risk_1["classes_by_risk_status"]
    metrics["progression_above_35_hours_after_round_1"] = risk_1["classes_above_35_hours"]
    metrics["progression_is_estimate_after_round_1"] = risk_1["is_estimate"]

    progress["step"] = "round_2_eligibility"
    unplaced_class_ids = await _unplaced_class_ids(loaded, version_id=active_version_id)
    metrics["round_2_authorized_classes"] = len(unplaced_class_ids)
    if unplaced_class_ids:
        progress["step"] = "round_2_authorization"
        await _authorize_classes(loaded, unplaced_class_ids)
        progress["step"] = "round_2_generation"
        round_2_job = await _run_generation(loaded, idempotency_key="phase2-round-2")
        timings["generation_round_2_s"] = round_2_job["seconds"]
        memory["round_2_peak_before_mib"] = round_2_job["peak_before_mib"]
        memory["round_2_peak_after_mib"] = round_2_job["peak_after_mib"]
        progress["step"] = "round_2_proposal_metrics"
        round_2_metrics = await _proposal_metrics(loaded, version_id=round_2_job["version_id"])
        round_2_metrics.update(
            {
                "status": round_2_job["status"],
                "result_code": round_2_job["result_code"],
                "strategy": round_2_job["strategy"],
                "authorized_class_ids": unplaced_class_ids,
            }
        )
        progress["step"] = "round_2_approval"
        approval_2 = await _approve_proposal(loaded, round_2_job["proposal_id"])
        timings["approval_round_2_s"] = approval_2["seconds"]
        active_version_id = approval_2["active_version_id"]
        metrics["round_2"] = round_2_metrics
        metrics["round_2_result_code"] = round_2_job["result_code"]
        metrics["round_2_classes_with_lessons"] = round_2_metrics["classes_with_lessons"]
        metrics["round_2_unplaced_minutes"] = round_2_metrics["unplaced"]["total_minutes"]
        metrics["round_2_classes_with_unplaced"] = round_2_metrics["unplaced"][
            "classes_with_unplaced"
        ]
        progress["step"] = "round_2_progression"
        progression, progression_s = await _read_progression(loaded)
        timings["progression_2_s"] = progression_s
        risk_2 = summarize_progression_risk(progression)
        metrics["progression_after_round_2"] = risk_2
        metrics["progression_risk_after_round_2"] = risk_2["classes_by_risk_status"]
        metrics["progression_above_35_hours_after_round_2"] = risk_2["classes_above_35_hours"]
        metrics["progression_is_estimate_after_round_2"] = risk_2["is_estimate"]
    else:
        metrics["round_2"] = {"skipped": "no_unplaced_classes"}

    progress["step"] = "final_progression_hours_cross_check"
    sample = sample_progression(progression.classes, progression.teachers)
    cross_check = cross_check_progression_hours(
        progression.classes,
        loaded.dsd_minutes_by_class,
        loaded.given_minutes_by_class,
    )
    metrics["progression_sample"] = sample
    metrics["dsd_sumarios_cross_check"] = cross_check
    metrics["dsd_sumarios_mismatches"] = cross_check["mismatch_count"]
    _require(
        cross_check["mismatch_count"] == 0,
        f"Progression hours mismatch DSD/Sumarios: {cross_check['mismatches'][:5]}",
    )

    progress["step"] = "scheduled_lesson_teacher_check"
    substitution = await _lesson_teacher_check(loaded, version_id=active_version_id)
    _require(
        substitution["mismatch_count"] == 0,
        "Scheduled lessons assigned to a teacher of another module: "
        f"{substitution['mismatches'][:5]}",
    )
    metrics["ho03_scheduled_lessons_checked"] = substitution["checked"]
    metrics["ho03_scheduled_teacher_mismatches"] = substitution["mismatch_count"]

    progress["step"] = "ho03_trial"
    trial_teacher = _pick_trial_teacher(progression.teachers)
    teacher_id = int(_field(trial_teacher, "teacher_id"))
    remaining_minutes = int(_field(trial_teacher, "remaining_minutes"))
    weeks_left = max(
        (float(_field(row, "weeks_left") or 0.0) for row in progression.classes),
        default=0.0,
    )
    baseline_teacher_rows = await _unplaced_rows_for_teacher(
        loaded, version_id=active_version_id, teacher_id=teacher_id
    )
    teacher_unplaced_before = sum(int(row["unplaced_minutes"]) for row in baseline_teacher_rows)
    blackout = await _apply_teacher_blackout(
        loaded,
        teacher_id=teacher_id,
        remaining_minutes=remaining_minutes,
        weeks_left=weeks_left,
    )
    _require(
        bool(blackout["blackout_days"])
        or blackout["remaining_capacity_minutes"] < remaining_minutes,
        "HO-03 trial 3 could not reduce teacher capacity below demand.",
    )
    trial_job = await _run_generation(loaded, idempotency_key="phase2-ho03-trial-3")
    timings["ho03_trial_generation_s"] = trial_job["seconds"]
    memory["ho03_peak_before_mib"] = trial_job["peak_before_mib"]
    memory["ho03_peak_after_mib"] = trial_job["peak_after_mib"]
    _require(
        trial_job["result_code"] == "PARTIAL",
        f"HO-03 trial 3 expected PARTIAL, got {trial_job['result_code']}",
    )
    trial_proposal_metrics = await _proposal_metrics(loaded, version_id=trial_job["version_id"])
    teacher_rows = await _unplaced_rows_for_teacher(
        loaded, version_id=trial_job["version_id"], teacher_id=teacher_id
    )
    teacher_causes: dict[str, int] = defaultdict(int)
    teacher_unplaced_minutes = 0
    for row in teacher_rows:
        teacher_causes[row["cause_code"]] += 1
        teacher_unplaced_minutes += row["unplaced_minutes"]
    _require(
        teacher_unplaced_minutes > teacher_unplaced_before,
        f"HO-03 trial 3 did not increase unplaced minutes for teacher {teacher_id}: "
        f"before={teacher_unplaced_before}, after={teacher_unplaced_minutes}",
    )
    teacher_related = {
        code
        for code in teacher_causes
        if code in {"INSUFFICIENT_TEACHER_TIME", "TEACHER_PRESENCE_RULES"}
    }
    _require(
        bool(teacher_related),
        f"HO-03 trial 3 produced no teacher-related cause for teacher {teacher_id}: "
        f"{dict(teacher_causes)}",
    )
    trial_substitution = await _lesson_teacher_check(
        loaded, version_id=trial_job["version_id"], only_teacher_id=teacher_id
    )
    _require(
        trial_substitution["mismatch_count"] == 0,
        "HO-03 trial 3 gave a teacher's module to another teacher: "
        f"{trial_substitution['mismatches'][:5]}",
    )
    metrics["ho03_trial"] = {
        "teacher_id": teacher_id,
        "teacher_name": _field(trial_teacher, "teacher_name"),
        "required_weekly_hours": _field(trial_teacher, "required_weekly_hours"),
        "remaining_minutes": remaining_minutes,
        "weeks_left": weeks_left,
        "blackout_days": blackout["blackout_days"],
        "remaining_capacity_minutes": blackout["remaining_capacity_minutes"],
        "status": trial_job["status"],
        "result_code": trial_job["result_code"],
        "strategy": trial_job["strategy"],
        "teacher_cause_counts": dict(sorted(teacher_causes.items())),
        "teacher_unplaced_minutes_before": teacher_unplaced_before,
        "teacher_unplaced_minutes": teacher_unplaced_minutes,
        "lessons_checked": trial_substitution["checked"],
        "mismatches": trial_substitution["mismatch_count"],
        "unplaced": trial_proposal_metrics["unplaced"],
    }
    metrics["ho03_trial_result_code"] = trial_job["result_code"]
    metrics["ho03_trial_teacher_unplaced_minutes_before"] = teacher_unplaced_before
    metrics["ho03_trial_teacher_unplaced_minutes"] = teacher_unplaced_minutes
    metrics["ho03_trial_lessons_checked"] = trial_substitution["checked"]

    progress["step"] = "complete"
    memory["process_peak_mib"] = peak_memory_mib()
    timings["phase_2_total_s"] = perf_counter() - phase_started
    return {
        "phase": config.phase,
        "metrics": metrics,
        "timings_s": timings,
        "memory_mib": memory,
    }


_PhaseChecks = Callable[
    [
        _LoadedSchool,
        argparse.Namespace,
        dict[str, Any],
        dict[str, float],
        dict[str, float],
        dict[str, str],
    ],
    Awaitable[dict[str, Any]],
]


async def _run_acceptance_phase(
    config: argparse.Namespace,
    *,
    label: str,
    prefix: str,
    checks_step: str,
    checks: _PhaseChecks,
) -> dict[str, Any]:
    """Load the school, run one phase's checks and always persist its report."""
    metrics: dict[str, Any] = {}
    timings: dict[str, float] = {}
    memory: dict[str, float] = {}
    progress: dict[str, str] = {"step": "load_school"}
    loaded: _LoadedSchool | None = None
    failure: BaseException | None = None
    report: dict[str, Any] = {}
    try:
        loaded = await _load_school(config, label=label, prefix=prefix)
        progress["step"] = checks_step
        report = await checks(loaded, config, metrics, timings, memory, progress)
    except BaseException as exc:
        failure = exc
        raise
    finally:
        try:
            if loaded is not None:
                await loaded.engine.dispose()
                await loaded.bootstrap_engine.dispose()
        finally:
            output_dir = loaded.output_dir if loaded is not None else config.output_dir
            report_path = output_dir / f"acceptance-phase-{config.phase}.json"
            if failure is not None:
                report = {
                    "phase": config.phase,
                    "metrics": metrics,
                    "timings_s": timings,
                    "memory_mib": memory,
                    "failed_at": progress["step"],
                    "error": f"{type(failure).__name__}: {failure}",
                }
            try:
                report_path.parent.mkdir(parents=True, exist_ok=True)
                report_path.write_text(
                    json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
                )
            except OSError as exc:
                if failure is None:
                    raise
                print(
                    f"Failed to write phase {config.phase} acceptance report {report_path}: {exc}",
                    file=sys.stderr,
                )

    if config.expected_json is not None:
        expected = json.loads(config.expected_json.read_text(encoding="utf-8"))
        mismatches = verify_expected_metrics(report["metrics"], expected)
        if mismatches:
            raise AssertionError("Expected metrics mismatch:\n" + "\n".join(mismatches))

    return report


async def run_phase_2(config: argparse.Namespace) -> dict[str, Any]:
    """Run Phase 2 generation acceptance checks against a real PostgreSQL instance."""
    return await _run_acceptance_phase(
        config,
        label="P2",
        prefix="p2",
        checks_step="phase_2_checks",
        checks=_run_phase_2_checks,
    )


async def run_phase_3(config: argparse.Namespace) -> dict[str, Any]:
    """Run Phase 3 buildings, availability and roles acceptance checks."""
    from scripts.school_acceptance_phase3 import run_phase_3 as _run_phase_3

    return await _run_phase_3(config)


async def run_phase_4(config: argparse.Namespace) -> dict[str, Any]:
    """Run Phase 4 school rules acceptance checks."""
    from scripts.school_acceptance_phase4_run import run_phase_4 as _run_phase_4

    return await _run_phase_4(config)


async def run_phase_5(config: argparse.Namespace) -> dict[str, Any]:
    """Run Phase 5 daily operations acceptance checks."""
    from scripts.school_acceptance_phase5 import run_phase_5 as _run_phase_5

    return await _run_phase_5(config)


async def run_phase_6(config: argparse.Namespace) -> dict[str, Any]:
    """Run Phase 6 publication protection acceptance checks."""
    from scripts.school_acceptance_phase6 import run_phase_6 as _run_phase_6

    return await _run_phase_6(config)


PHASE_RUNNERS: dict[int, Callable[[argparse.Namespace], Awaitable[dict[str, Any]]]] = {
    1: run_phase_1,
    2: run_phase_2,
    3: run_phase_3,
    4: run_phase_4,
    5: run_phase_5,
    6: run_phase_6,
}


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse and validate CLI arguments for the local school acceptance runner."""
    parser = argparse.ArgumentParser(description="Run Cronos local school acceptance checks.")
    parser.add_argument("--handover-dir", type=Path, required=True)
    parser.add_argument("--phase", type=int, default=1, choices=sorted(PHASE_RUNNERS))
    parser.add_argument("--cutoff-date", type=date.fromisoformat, default=None)
    parser.add_argument("--generation-start", type=date.fromisoformat, default=None)
    parser.add_argument("--preferred-end", type=date.fromisoformat, default=None)
    parser.add_argument("--hard-end", type=date.fromisoformat, default=None)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--expected-json", type=Path, default=None)
    parser.add_argument("--phase4-choices", type=Path, default=None)
    args = parser.parse_args(argv)
    if args.phase >= 4 and args.phase4_choices is None:
        parser.error("--phase4-choices is required from phase 4 on.")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    config = parse_args(argv)
    report = asyncio.run(PHASE_RUNNERS[config.phase](config))
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
