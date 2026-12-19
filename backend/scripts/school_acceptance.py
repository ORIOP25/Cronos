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
) -> tuple[bytes, int, float]:
    """Populate the ``Horas já dadas`` column of a Cronos opening-hours CSV template."""
    reader = csv.reader(io.StringIO(template_raw.decode("utf-8-sig")), delimiter=";")
    headers = next(reader)
    col_cls = headers.index("Nome da turma")
    col_subj = headers.index("Nome da disciplina")
    col_mod = headers.index("Código do módulo")
    col_given = headers.index("Horas já dadas")

    matched_rows = 0
    matched_hours = 0.0
    filled_rows: list[list[str]] = []
    for row in reader:
        key = (row[col_cls], row[col_subj], row[col_mod])
        hours = given_hours.get(key, 0.0)
        if hours > 0:
            row[col_given] = f"{hours:g}"
            matched_rows += 1
            matched_hours += hours
        filled_rows.append(row)

    return csv_bytes(headers, filled_rows), matched_rows, matched_hours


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
) -> tuple[dict[str, Any], dict[str, float]]:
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
    filled_csv, matched_rows, matched_hours = fill_opening_hours_template(template_raw, given_hours)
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
    return metrics, timings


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
        room = models.Room(
            name="Sala 1", capacity=30, organization_id=org_id, room_type_id=normal_rt_id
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


async def run_phase_1(config: argparse.Namespace) -> dict[str, Any]:
    """Run Phase 1 handover acceptance checks against a real PostgreSQL instance."""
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
            org_name="Escola Aceitacao P1",
            clerk_org_id=f"org_p1_{uuid4().hex[:8]}",
            clerk_user_id=f"user_p1_{uuid4().hex[:8]}",
            email=f"admin.p1.{uuid4().hex[:8]}@example.invalid",
        )
        timeslots_count = await _configure_calendar(
            session_factory, org_id, membership_id, cal_spec
        )
        room_metrics = await _import_rooms(session_factory, org_id, actor, cfg["salas"], output_dir)
        dsd_metrics, dsd_timings = await _import_dsd_and_verify_invariants(
            session_factory, org_id, membership_id, actor, sources_dir, cfg, cal_spec, output_dir
        )
        oh_metrics, oh_timings = await _import_opening_hours(
            session_factory, org_id, actor, sources_dir, config.cutoff_date, output_dir
        )
        settle_metrics, settle_timings = await _verify_four_week_settlement(
            bootstrap_factory, session_factory, cal_spec
        )
    finally:
        await engine.dispose()
        await bootstrap_engine.dispose()

    metrics: dict[str, Any] = {
        "timeslots_generated": timeslots_count,
        "calendar_breaks": len(cal_spec.breaks),
        "calendar_general_holidays": len(cal_spec.general_holidays),
        **room_metrics,
        **dsd_metrics,
        **oh_metrics,
        **settle_metrics,
    }
    timings: dict[str, float] = {**dsd_timings, **oh_timings, **settle_timings}
    report = {"phase": config.phase, "metrics": metrics, "timings_s": timings}
    report_path = output_dir / f"acceptance-phase-{config.phase}.json"
    report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    if config.expected_json is not None:
        expected = json.loads(config.expected_json.read_text(encoding="utf-8"))
        mismatches = verify_expected_metrics(metrics, expected)
        if mismatches:
            raise AssertionError("Expected metrics mismatch:\n" + "\n".join(mismatches))

    return report


PHASE_RUNNERS: dict[int, Callable[[argparse.Namespace], Awaitable[dict[str, Any]]]] = {
    1: run_phase_1,
}


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse and validate CLI arguments for the local school acceptance runner."""
    parser = argparse.ArgumentParser(description="Run Cronos local school acceptance checks.")
    parser.add_argument("--handover-dir", type=Path, required=True)
    parser.add_argument("--phase", type=int, default=1, choices=sorted(PHASE_RUNNERS))
    parser.add_argument("--cutoff-date", type=date.fromisoformat, default=None)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--expected-json", type=Path, default=None)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    config = parse_args(argv)
    report = asyncio.run(PHASE_RUNNERS[config.phase](config))
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
