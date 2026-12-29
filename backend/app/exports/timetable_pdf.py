"""Pure A4 portrait timetable PDF renderer and deterministic ZIP builder (Phase 6, W15/W16).

No database, no HTTP layer, and no system clock: identical requests always produce
identical bytes (ReportLab ``invariant=1`` and fixed ZIP timestamps).
"""

from __future__ import annotations

import io
import re
import threading
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, time, timedelta
from pathlib import Path
from typing import Literal

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

# ---------------------------------------------------------------------------
# Public immutable input types
# ---------------------------------------------------------------------------

BlockKind = Literal["lesson", "group", "protected_role", "role", "meeting"]
EntityKind = Literal["class", "teacher"]


@dataclass(frozen=True)
class TimetableBlock:
    school_date: date
    start_time: time
    end_time: time
    subject_name: str
    teacher_name: str
    class_names: tuple[str, ...] = ()
    room_name: str | None = None
    building_name: str | None = None
    kind: BlockKind = "lesson"
    cancelled: bool = False
    label: str | None = None


@dataclass(frozen=True)
class HolidayEntry:
    name: str
    start_date: date
    end_date: date


@dataclass(frozen=True)
class SubjectTeacherEntry:
    subject_name: str
    teacher_name: str


@dataclass(frozen=True)
class TimetableEntity:
    entity_id: int
    kind: EntityKind
    name: str
    blocks: tuple[TimetableBlock, ...] = ()
    subjects: tuple[SubjectTeacherEntry, ...] = ()
    class_director_name: str | None = None
    course_director_name: str | None = None
    internship_dates: frozenset[date] = frozenset()


@dataclass(frozen=True)
class TimetablePdfRequest:
    school_name: str
    date_from: date
    date_to: date
    revision: int
    issued_date: date
    show_building: bool = False
    holidays: tuple[HolidayEntry, ...] = ()
    entities: tuple[TimetableEntity, ...] = ()
    grid_times: tuple[tuple[time, time], ...] = ()
    published_until: date | None = None


# ---------------------------------------------------------------------------
# Fonts (IBM Plex Sans TTF, OFL, full European Latin coverage)
# ---------------------------------------------------------------------------

_FONT_REGULAR = "IBMPlexSans-Regular"
_FONT_MEDIUM = "IBMPlexSans-Medium"
_FONT_BOLD = "IBMPlexSans-Bold"
_FONTS_DIR = Path(__file__).resolve().parent / "fonts"
_FONT_LOCK = threading.Lock()
_FONTS_READY = False


def _ensure_fonts() -> None:
    global _FONTS_READY
    if _FONTS_READY:
        return
    with _FONT_LOCK:
        if _FONTS_READY:
            return
        for name, filename in (
            (_FONT_REGULAR, "IBMPlexSans-Regular.ttf"),
            (_FONT_MEDIUM, "IBMPlexSans-Medium.ttf"),
            (_FONT_BOLD, "IBMPlexSans-Bold.ttf"),
        ):
            if name not in pdfmetrics.getRegisteredFontNames():
                pdfmetrics.registerFont(TTFont(name, str(_FONTS_DIR / filename)))
        _FONTS_READY = True


# ---------------------------------------------------------------------------
# Visual constants (B&W-safe: borders, weight, patterns and explicit labels)
# ---------------------------------------------------------------------------

_PAGE_W, _PAGE_H = A4
_MARGIN_X = 24.0
_MARGIN_TOP = 22.0
_MARGIN_BOTTOM = 20.0
_HEADER_H = 32.0
_FOOTER_H = 14.0
_WEEK_GAP = 7.0
_WEEK_TITLE_H = 11.5
_DAY_HEADER_H = 13.0
_TIME_COL_W = 40.0

_INK = colors.HexColor("#111827")
_MUTED = colors.HexColor("#4B5563")
_BORDER = colors.HexColor("#374151")
_GRID_LINE = colors.HexColor("#CBD5E1")
_FILL_WHITE = colors.white
_FILL_SOFT = colors.HexColor("#F3F4F6")
_FILL_HOLIDAY = colors.HexColor("#E5E7EB")
_FILL_ROLE = colors.HexColor("#ECEEF2")
_FILL_CANCELLED = colors.HexColor("#F9FAFB")

_WEEKDAYS_PT = ("Seg", "Ter", "Qua", "Qui", "Sex", "Sáb", "Dom")
_MONTHS_SHORT_PT = (
    "jan",
    "fev",
    "mar",
    "abr",
    "mai",
    "jun",
    "jul",
    "ago",
    "set",
    "out",
    "nov",
    "dez",
)
_DEFAULT_BANDS: tuple[tuple[time, time], ...] = (
    (time(8, 30), time(9, 30)),
    (time(9, 30), time(10, 30)),
    (time(10, 45), time(11, 45)),
    (time(11, 45), time(12, 45)),
    (time(14, 0), time(15, 0)),
    (time(15, 0), time(16, 0)),
)
_UNSAFE_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_WHITESPACE_RE = re.compile(r"\s+")
_ZIP_FIXED_DT = (1980, 1, 1, 0, 0, 0)


# ---------------------------------------------------------------------------
# Formatting and legend helpers
# ---------------------------------------------------------------------------


def _fmt_date(value: date) -> str:
    return f"{value.day:02d}/{value.month:02d}/{value.year:04d}"


def _fmt_time(value: time) -> str:
    return f"{value.hour:02d}:{value.minute:02d}"


def _fmt_day_header(day: date) -> str:
    return f"{_WEEKDAYS_PT[day.weekday()]} {day.day:02d}/{day.month:02d}"


def _fmt_week_label(monday: date, num_days: int) -> str:
    last = monday + timedelta(days=num_days - 1)
    m_start = _MONTHS_SHORT_PT[monday.month - 1]
    m_end = _MONTHS_SHORT_PT[last.month - 1]
    if monday.month == last.month:
        return f"Semana de {monday.day:02d} a {last.day:02d} {m_end} {last.year}"
    return f"Semana de {monday.day:02d} {m_start} a {last.day:02d} {m_end} {last.year}"


class _Legend:
    """Assigns deterministic ``[N]`` references for strings too long for a cell."""

    def __init__(self) -> None:
        self._index: dict[str, int] = {}
        self.entries: list[tuple[int, str]] = []

    def next_number(self, text: str) -> int:
        clean = text.strip()
        existing = self._index.get(clean)
        return existing if existing is not None else len(self.entries) + 1

    def register(self, text: str) -> str:
        clean = text.strip()
        number = self._index.get(clean)
        if number is None:
            number = len(self.entries) + 1
            self._index[clean] = number
            self.entries.append((number, clean))
        return f"[{number}]"


class _TextMeasurer:
    """Small per-render cache over ReportLab's ``stringWidth``."""

    def __init__(self) -> None:
        self._cache: dict[tuple[str, str, float], float] = {}

    def width(self, text: str, font_name: str, font_size: float) -> float:
        key = (text, font_name, font_size)
        cached = self._cache.get(key)
        if cached is None:
            cached = pdfmetrics.stringWidth(text, font_name, font_size)
            self._cache[key] = cached
        return cached

    def wrap_upto(
        self, text: str, font_name: str, font_size: float, max_width: float, max_lines: int
    ) -> list[str] | None:
        """Return wrapped lines if *text* fits cleanly without truncation, else ``None``."""
        if not text:
            return []
        if max_width <= 0 or max_lines <= 0:
            return None
        if self.width(text, font_name, font_size) <= max_width:
            return [text]
        words = text.split(" ")
        lines: list[str] = []
        current = ""
        for word in words:
            if not word:
                continue
            candidate = word if not current else f"{current} {word}"
            if self.width(candidate, font_name, font_size) <= max_width:
                current = candidate
                continue
            if not current:
                return None
            lines.append(current)
            if len(lines) >= max_lines:
                return None
            if self.width(word, font_name, font_size) > max_width:
                return None
            current = word
        if current:
            lines.append(current)
        return lines if len(lines) <= max_lines else None

    def wrap_always(
        self, text: str, font_name: str, font_size: float, max_width: float
    ) -> list[str]:
        """Wrap *text* into lines within *max_width*, breaking oversized tokens by character."""
        if not text:
            return []
        if max_width <= 0:
            return [text]
        lines: list[str] = []
        current = ""
        for word in text.split(" "):
            if not word:
                continue
            candidate = word if not current else f"{current} {word}"
            if self.width(candidate, font_name, font_size) <= max_width:
                current = candidate
                continue
            if current:
                lines.append(current)
                current = ""
            if self.width(word, font_name, font_size) <= max_width:
                current = word
                continue
            chunk = ""
            for ch in word:
                trial = f"{chunk}{ch}"
                if chunk and self.width(trial, font_name, font_size) > max_width:
                    lines.append(chunk)
                    chunk = ch
                else:
                    chunk = trial
            current = chunk
        if current:
            lines.append(current)
        return lines


# ---------------------------------------------------------------------------
# Pure schedule shaping (chunks, time axis, merging consecutive blocks)
# ---------------------------------------------------------------------------


def _week_mondays(date_from: date, date_to: date) -> list[date]:
    if date_to < date_from:
        return []
    first = date_from - timedelta(days=date_from.weekday())
    last = date_to - timedelta(days=date_to.weekday())
    mondays: list[date] = []
    cur = first
    while cur <= last:
        mondays.append(cur)
        cur += timedelta(days=7)
    return mondays


def _chunk_mondays(mondays: Sequence[date], size: int = 4) -> list[tuple[date, ...]]:
    return [tuple(mondays[i : i + size]) for i in range(0, len(mondays), size)]


def _merge_key(block: TimetableBlock) -> tuple:
    return (
        block.subject_name,
        block.teacher_name,
        block.class_names,
        block.room_name,
        block.building_name,
        block.kind,
        block.cancelled,
        block.label,
    )


def _merge_consecutive_blocks(blocks: Sequence[TimetableBlock]) -> list[TimetableBlock]:
    """Join contiguous identical blocks on the same day even across concurrent blocks (W15)."""
    groups: dict[tuple[date, tuple], list[TimetableBlock]] = {}
    for block in blocks:
        groups.setdefault((block.school_date, _merge_key(block)), []).append(block)
    merged: list[TimetableBlock] = []
    for day, key in sorted(groups):
        ordered = sorted(groups[(day, key)], key=lambda b: (b.start_time, b.end_time))
        current: TimetableBlock | None = None
        for block in ordered:
            if current is not None and current.end_time == block.start_time:
                current = TimetableBlock(
                    school_date=current.school_date,
                    start_time=current.start_time,
                    end_time=block.end_time,
                    subject_name=current.subject_name,
                    teacher_name=current.teacher_name,
                    class_names=current.class_names,
                    room_name=current.room_name,
                    building_name=current.building_name,
                    kind=current.kind,
                    cancelled=current.cancelled,
                    label=current.label,
                )
            else:
                if current is not None:
                    merged.append(current)
                current = block
        if current is not None:
            merged.append(current)
    return sorted(merged, key=lambda b: (b.school_date, b.start_time, b.end_time, _merge_key(b)))


def _assign_overlap_lanes(
    blocks: Sequence[TimetableBlock],
) -> list[tuple[TimetableBlock, int, int]]:
    """Assign ``(block, lane_index, lane_count)`` per overlapping cluster on a single day."""
    if not blocks:
        return []
    ordered = sorted(blocks, key=lambda b: (b.start_time, b.end_time, _merge_key(b)))
    clusters: list[list[TimetableBlock]] = []
    cluster_end: time | None = None
    for block in ordered:
        if cluster_end is None or block.start_time >= cluster_end:
            clusters.append([block])
            cluster_end = block.end_time
        else:
            clusters[-1].append(block)
            if block.end_time > cluster_end:
                cluster_end = block.end_time

    placed: list[tuple[TimetableBlock, int, int]] = []
    for cluster in clusters:
        lane_ends: list[time] = []
        assignments: list[tuple[TimetableBlock, int]] = []
        for block in cluster:
            lane_idx = next(
                (idx for idx, end in enumerate(lane_ends) if end <= block.start_time),
                None,
            )
            if lane_idx is None:
                lane_idx = len(lane_ends)
                lane_ends.append(block.end_time)
            else:
                lane_ends[lane_idx] = block.end_time
            assignments.append((block, lane_idx))
        num_lanes = len(lane_ends)
        placed.extend((block, lane_idx, num_lanes) for block, lane_idx in assignments)
    return placed


def _build_time_bands(
    grid_times: Sequence[tuple[time, time]], blocks: Sequence[TimetableBlock]
) -> list[tuple[time, time]]:
    """Derive non-overlapping ordered time bands covering both grid slots and blocks."""
    raw_intervals = list(grid_times)
    raw_intervals.extend((b.start_time, b.end_time) for b in blocks if b.start_time < b.end_time)
    if not raw_intervals:
        return list(_DEFAULT_BANDS)

    points = sorted({t for start, end in raw_intervals for t in (start, end)})
    bands: list[tuple[time, time]] = []
    for i in range(len(points) - 1):
        a, b = points[i], points[i + 1]
        # Keep only intervals actually covered by at least one slot or block.
        if any(s <= a and b <= e for s, e in raw_intervals):
            bands.append((a, b))
    return bands or list(_DEFAULT_BANDS)


def _holidays_for_range(
    holidays: Sequence[HolidayEntry], start: date, end: date
) -> list[HolidayEntry]:
    hits = [h for h in holidays if h.start_date <= end and h.end_date >= start]
    return sorted(hits, key=lambda h: (h.start_date, h.end_date, h.name))


def _holiday_name_for_day(holidays: Sequence[HolidayEntry], day: date) -> str | None:
    for entry in holidays:
        if entry.start_date <= day <= entry.end_date:
            return entry.name
    return None


def _compose_block_lines(
    block: TimetableBlock, entity_kind: EntityKind, *, show_building: bool
) -> tuple[str, str]:
    """Return ``(primary_line, secondary_line)`` respecting W15 and F6-D30/D31/D32."""
    location_parts: list[str] = []
    if block.room_name:
        location_parts.append(block.room_name)
    if show_building and block.building_name:
        location_parts.append(block.building_name)
    location = " · ".join(location_parts)

    prefix = "Sem aula — " if block.cancelled else ""
    if block.kind in ("role", "protected_role", "meeting"):
        title = f"{prefix}{block.label or block.subject_name}"
        tag = {
            "protected_role": "Cargo protegido",
            "role": "Cargo",
            "meeting": "Reunião",
        }[block.kind]
        meta = f"{tag} · {location}" if location else tag
        return title, meta
    if entity_kind == "teacher":
        classes = ", ".join(block.class_names)
        head_parts = [p for p in (classes, location) if p]
        primary = f"{prefix}{' · '.join(head_parts)}" if head_parts else f"{prefix}Aula"
        secondary = block.label or block.subject_name
        if block.kind == "group":
            secondary = f"Grupo · {secondary}"
        return primary, secondary

    subject = block.label or block.subject_name
    if block.kind == "group":
        subject = f"Grupo · {subject}"
    primary = f"{prefix}{subject}"
    meta_parts = [p for p in (block.teacher_name, location) if p]
    return primary, " · ".join(meta_parts)


# ---------------------------------------------------------------------------
# Drawing helpers
# ---------------------------------------------------------------------------


def _draw_page_header(
    c: Canvas,
    measurer: _TextMeasurer,
    request: TimetablePdfRequest,
    entity: TimetableEntity,
    chunk_start: date,
    chunk_end: date,
    page_note: str,
) -> float:
    left = _MARGIN_X
    right = _PAGE_W - _MARGIN_X
    top = _PAGE_H - _MARGIN_TOP

    date_range = f"{_fmt_date(chunk_start)} a {_fmt_date(chunk_end)}"
    right_top = f"{date_range}  |  Revisão {request.revision}"
    right_bot = f"Emitido a {_fmt_date(request.issued_date)}  ·  {page_note}"
    right_w = max(
        measurer.width(right_top, _FONT_MEDIUM, 7.6),
        measurer.width(right_bot, _FONT_REGULAR, 7.0),
    )
    left_max_w = max(120.0, (right - left) - right_w - 14.0)

    school_lines = measurer.wrap_always(request.school_name, _FONT_MEDIUM, 7.2, left_max_w)
    kind_label = "Turma" if entity.kind == "class" else "Professor"
    title_lines = measurer.wrap_always(f"{kind_label}: {entity.name}", _FONT_BOLD, 11.4, left_max_w)

    c.setFillColor(_MUTED)
    c.setFont(_FONT_MEDIUM, 7.2)
    cur_y = top - 8
    for line in school_lines[:2]:
        c.drawString(left, cur_y, line)
        cur_y -= 8.4

    c.setFillColor(_INK)
    c.setFont(_FONT_BOLD, 11.4)
    title_y = cur_y - 3.5
    for line in title_lines[:2]:
        c.drawString(left, title_y, line)
        title_y -= 12.6

    c.setFillColor(_INK)
    c.setFont(_FONT_MEDIUM, 7.6)
    c.drawRightString(right, top - 9, right_top)

    c.setFillColor(_MUTED)
    c.setFont(_FONT_REGULAR, 7.0)
    c.drawRightString(right, top - 20, right_bot)

    divider_y = min(top - 28, title_y + 8.5)
    c.setStrokeColor(_BORDER)
    c.setLineWidth(0.9)
    c.line(left, divider_y, right, divider_y)
    return divider_y - 6.0


def _draw_page_footer(c: Canvas, entity_name: str, page_number: int) -> None:
    y = _MARGIN_BOTTOM - 8
    c.setStrokeColor(_GRID_LINE)
    c.setLineWidth(0.5)
    c.line(_MARGIN_X, y + 8, _PAGE_W - _MARGIN_X, y + 8)
    c.setFillColor(_MUTED)
    c.setFont(_FONT_REGULAR, 6.6)
    c.drawString(_MARGIN_X, y, entity_name)
    c.drawRightString(_PAGE_W - _MARGIN_X, y, f"Página {page_number}")


def _draw_text_centered_lines(
    c: Canvas,
    x: float,
    y_bottom: float,
    width: float,
    height: float,
    lines: Sequence[str],
    font_name: str,
    font_size: float,
    color: colors.Color,
) -> None:
    if not lines:
        return
    leading = font_size * 1.18
    total_h = leading * len(lines)
    y_top = y_bottom + (height + total_h) / 2.0 - font_size * 0.85
    c.setFillColor(color)
    c.setFont(font_name, font_size)
    cx = x + width / 2.0
    for idx, line in enumerate(lines):
        c.drawCentredString(cx, y_top - idx * leading, line)


def _draw_block_cell(
    c: Canvas,
    measurer: _TextMeasurer,
    legend: _Legend,
    x: float,
    y: float,
    w: float,
    h: float,
    block: TimetableBlock,
    entity_kind: EntityKind,
    *,
    show_building: bool,
) -> None:
    pad_x = 3.0
    pad_y = 2.0
    inner_h = h - 2 * pad_y

    is_role_or_meeting = block.kind in ("role", "protected_role", "meeting")
    fill = (
        _FILL_CANCELLED if block.cancelled else (_FILL_ROLE if is_role_or_meeting else _FILL_WHITE)
    )
    c.setFillColor(fill)
    c.setStrokeColor(_BORDER)
    c.setLineWidth(0.65)
    if block.cancelled:
        c.setDash(2.5, 2.0)
    c.rect(x + 0.5, y + 0.5, w - 1.0, h - 1.0, stroke=1, fill=1)
    if block.cancelled:
        c.setDash()

    # Left accent bar (structural distinction usable in B&W)
    bar_w = 2.2
    if block.cancelled:
        c.setFillColor(_MUTED)
        c.rect(x + 0.5, y + 0.5, 1.2, h - 1.0, stroke=0, fill=1)
    elif block.kind == "group":
        c.setFillColor(_BORDER)
        c.rect(x + 0.5, y + 0.5, bar_w, h - 1.0, stroke=0, fill=1)
        c.setFillColor(_GRID_LINE)
        c.rect(x + 0.5 + bar_w + 0.8, y + 0.5, 1.0, h - 1.0, stroke=0, fill=1)
    elif is_role_or_meeting:
        c.setFillColor(_MUTED)
        c.rect(x + 0.5, y + 0.5, bar_w, h - 1.0, stroke=0, fill=1)
    else:
        c.setFillColor(_INK)
        c.rect(x + 0.5, y + 0.5, 1.8, h - 1.0, stroke=0, fill=1)

    primary, secondary = _compose_block_lines(block, entity_kind, show_building=show_building)
    left_offset = 4.2 if block.kind == "group" else 3.2
    tx = x + left_offset
    tw = max(4.0, w - left_offset - pad_x)

    # Choose crisp readable font sizes proportional to cell height
    primary_size = 6.2 if inner_h >= 19 else 5.4
    secondary_size = 5.4 if inner_h >= 19 else 4.8
    p_lead = primary_size * 1.16
    s_lead = secondary_size * 1.15

    max_p_lines = 2 if inner_h >= (p_lead * 2 + s_lead + 1.5) else 1
    p_lines = measurer.wrap_upto(primary, _FONT_BOLD, primary_size, tw, max_p_lines)
    primary_deferred = False
    if p_lines is None:
        # Try slightly smaller font before falling back to legend marker [N]
        compact_size = 5.2
        p_lines = measurer.wrap_upto(
            primary, _FONT_BOLD, compact_size, tw, 2 if inner_h >= 18 else 1
        )
        if p_lines is not None:
            primary_size = compact_size
            p_lead = primary_size * 1.14
        else:
            primary_deferred = True
            p_lines = [""]

    s_lines: list[str] = []
    remaining_h = inner_h - len(p_lines) * p_lead
    if secondary and remaining_h >= secondary_size * 1.05:
        if primary_deferred:
            p_lines = [legend.register(primary)]
        max_s_lines = 2 if remaining_h >= s_lead * 2 else 1
        wrapped_s = measurer.wrap_upto(secondary, _FONT_REGULAR, secondary_size, tw, max_s_lines)
        if wrapped_s is None:
            compact_s = 4.7
            wrapped_s = measurer.wrap_upto(secondary, _FONT_REGULAR, compact_s, tw, max_s_lines)
            if wrapped_s is not None:
                secondary_size = compact_s
                s_lead = secondary_size * 1.12
            else:
                wrapped_s = [legend.register(secondary)]
        s_lines = wrapped_s
    elif secondary:
        # Never register an orphaned legend entry: defer registering primary until we know
        # whether one combined [N] marker or separate [N] markers will actually render.
        next_marker = f"[{legend.next_number(secondary)}]"
        if not primary_deferred and (
            measurer.width(f"{p_lines[-1]} {next_marker}", _FONT_BOLD, primary_size) <= tw
        ):
            p_lines[-1] = f"{p_lines[-1]} {legend.register(secondary)}"
        else:
            p_lines = [legend.register(f"{primary} — {secondary}")]
    elif primary_deferred:
        p_lines = [legend.register(primary)]

    total_text_h = len(p_lines) * p_lead + len(s_lines) * s_lead
    cur_y = y + (h + total_text_h) / 2.0 - primary_size * 0.85

    c.setFillColor(_INK if not block.cancelled else _MUTED)
    c.setFont(_FONT_BOLD, primary_size)
    for line in p_lines:
        c.drawString(tx, cur_y, line)
        cur_y -= p_lead

    if s_lines:
        cur_y -= (secondary_size - primary_size) * 0.1
        c.setFillColor(_MUTED)
        c.setFont(_FONT_REGULAR, secondary_size)
        for line in s_lines:
            c.drawString(tx, cur_y, line)
            cur_y -= s_lead


def _draw_week_grid(
    c: Canvas,
    measurer: _TextMeasurer,
    legend: _Legend,
    entity: TimetableEntity,
    request: TimetablePdfRequest,
    monday: date,
    num_days: int,
    bands: Sequence[tuple[time, time]],
    blocks_by_day: dict[date, list[TimetableBlock]],
    holidays: Sequence[HolidayEntry],
    x: float,
    y_top: float,
    width: float,
    height: float,
) -> None:
    # Week title strip
    c.setFillColor(_INK)
    c.setFont(_FONT_BOLD, 7.2)
    c.drawString(x, y_top - 8.5, _fmt_week_label(monday, num_days))

    grid_top = y_top - _WEEK_TITLE_H
    grid_h = height - _WEEK_TITLE_H
    header_y = grid_top - _DAY_HEADER_H
    body_h = grid_h - _DAY_HEADER_H
    body_bottom = header_y - body_h
    day_col_w = (width - _TIME_COL_W) / num_days
    row_h = body_h / max(1, len(bands))

    # Header bar
    c.setFillColor(_FILL_SOFT)
    c.setStrokeColor(_BORDER)
    c.setLineWidth(0.6)
    c.rect(x, header_y, width, _DAY_HEADER_H, stroke=1, fill=1)

    c.setFillColor(_MUTED)
    c.setFont(_FONT_BOLD, 6.2)
    c.drawCentredString(x + _TIME_COL_W / 2.0, header_y + 4.0, "Hora")

    # Day columns metadata
    day_list = [monday + timedelta(days=i) for i in range(num_days)]
    for col_idx, day in enumerate(day_list):
        col_x = x + _TIME_COL_W + col_idx * day_col_w
        c.setStrokeColor(_BORDER)
        c.setLineWidth(0.45)
        c.line(col_x, body_bottom, col_x, grid_top)

        c.setFillColor(_INK)
        c.setFont(_FONT_BOLD, 6.4)
        c.drawCentredString(col_x + day_col_w / 2.0, header_y + 4.0, _fmt_day_header(day))

    # Time axis & horizontal grid lines
    for row_idx, (band_start, band_end) in enumerate(bands):
        ry_top = header_y - row_idx * row_h
        ry_bot = ry_top - row_h
        c.setStrokeColor(_GRID_LINE)
        c.setLineWidth(0.35)
        c.line(x, ry_bot, x + width, ry_bot)

        time_label = f"{_fmt_time(band_start)}–{_fmt_time(band_end)}"
        c.setFillColor(_MUTED)
        c.setFont(_FONT_REGULAR, 5.4 if row_h >= 12 else 4.8)
        c.drawCentredString(x + _TIME_COL_W / 2.0, ry_bot + (row_h - 5.0) / 2.0 + 0.8, time_label)

    # Outer border
    c.setStrokeColor(_BORDER)
    c.setLineWidth(0.65)
    c.rect(x, body_bottom, width, grid_h, stroke=1, fill=0)

    # Map band start/end to row index for fast merged span placement
    start_idx = {b[0]: idx for idx, b in enumerate(bands)}
    end_idx = {b[1]: idx for idx, b in enumerate(bands)}

    for col_idx, day in enumerate(day_list):
        col_x = x + _TIME_COL_W + col_idx * day_col_w
        if day < request.date_from or day > request.date_to:
            c.setFillColor(_FILL_SOFT)
            c.rect(col_x + 0.5, body_bottom + 0.5, day_col_w - 1.0, body_h - 1.0, stroke=0, fill=1)
            continue
        holiday_name = _holiday_name_for_day(holidays, day)
        is_unpublished = request.published_until is not None and day > request.published_until
        is_fct = day in entity.internship_dates

        if holiday_name is not None:
            c.setFillColor(_FILL_HOLIDAY)
            c.setStrokeColor(_BORDER)
            c.setLineWidth(0.5)
            c.rect(col_x + 0.5, body_bottom + 0.5, day_col_w - 1.0, body_h - 1.0, stroke=1, fill=1)
            wrapped = measurer.wrap_upto(holiday_name, _FONT_BOLD, 6.4, day_col_w - 8.0, 3)
            label_lines = wrapped if wrapped is not None else [legend.register(holiday_name)]
            _draw_text_centered_lines(
                c, col_x, body_bottom, day_col_w, body_h, label_lines, _FONT_BOLD, 6.4, _INK
            )
            continue

        if is_unpublished and not blocks_by_day.get(day):
            c.setFillColor(_FILL_SOFT)
            c.rect(col_x + 0.5, body_bottom + 0.5, day_col_w - 1.0, body_h - 1.0, stroke=0, fill=1)
            _draw_text_centered_lines(
                c,
                col_x,
                body_bottom,
                day_col_w,
                body_h,
                ("Por publicar",),
                _FONT_MEDIUM,
                6.0,
                _MUTED,
            )
            continue

        day_blocks = blocks_by_day.get(day, [])
        if is_fct and not day_blocks:
            c.setFillColor(_FILL_SOFT)
            c.setStrokeColor(_BORDER)
            c.setLineWidth(0.45)
            c.rect(col_x + 0.5, body_bottom + 0.5, day_col_w - 1.0, body_h - 1.0, stroke=1, fill=1)
            _draw_text_centered_lines(
                c, col_x, body_bottom, day_col_w, body_h, ("FCT",), _FONT_BOLD, 7.2, _INK
            )
            continue

        if is_fct and day_blocks:
            c.setFillColor(_FILL_SOFT)
            c.rect(col_x + 0.5, body_bottom + 0.5, day_col_w - 1.0, body_h - 1.0, stroke=0, fill=1)

        for block, lane_idx, num_lanes in _assign_overlap_lanes(day_blocks):
            r_start = start_idx.get(block.start_time)
            r_end = end_idx.get(block.end_time)
            if r_start is None or r_end is None or r_end < r_start:
                continue
            cell_top = header_y - r_start * row_h
            cell_h = (r_end - r_start + 1) * row_h
            lane_w = day_col_w / num_lanes
            lane_x = col_x + lane_idx * lane_w
            _draw_block_cell(
                c,
                measurer,
                legend,
                lane_x,
                cell_top - cell_h,
                lane_w,
                cell_h,
                block,
                entity.kind,
                show_building=request.show_building,
            )


def _draw_info_page(
    c: Canvas,
    measurer: _TextMeasurer,
    request: TimetablePdfRequest,
    entity: TimetableEntity,
    chunk_start: date,
    chunk_end: date,
    holidays: Sequence[HolidayEntry],
    legend: _Legend,
    page_number: int,
) -> None:
    y = _draw_page_header(
        c, measurer, request, entity, chunk_start, chunk_end, "Informação complementar"
    )
    left = _MARGIN_X
    width = _PAGE_W - 2 * _MARGIN_X
    y -= 6

    def _section_title(title: str) -> None:
        nonlocal y
        c.setFillColor(_INK)
        c.setFont(_FONT_BOLD, 9.0)
        c.drawString(left, y - 9, title)
        y -= 13
        c.setStrokeColor(_BORDER)
        c.setLineWidth(0.55)
        c.line(left, y, left + width, y)
        y -= 8

    # Directors (class only)
    if entity.kind == "class" and (entity.class_director_name or entity.course_director_name):
        _section_title("Direção")
        name_max_w = width - 98
        if entity.class_director_name:
            d_lines = measurer.wrap_always(
                entity.class_director_name, _FONT_MEDIUM, 8.2, name_max_w
            )
            c.setFont(_FONT_REGULAR, 8.2)
            c.setFillColor(_MUTED)
            c.drawString(left, y - 8, "Diretor de turma:")
            c.setFillColor(_INK)
            c.setFont(_FONT_MEDIUM, 8.2)
            for li, line in enumerate(d_lines):
                c.drawString(left + 95, y - 8 - li * 10.2, line)
            y -= max(14.0, len(d_lines) * 10.2 + 4.0)
        if entity.course_director_name:
            d_lines = measurer.wrap_always(
                entity.course_director_name, _FONT_MEDIUM, 8.2, name_max_w
            )
            c.setFont(_FONT_REGULAR, 8.2)
            c.setFillColor(_MUTED)
            c.drawString(left, y - 8, "Diretor de curso:")
            c.setFillColor(_INK)
            c.setFont(_FONT_MEDIUM, 8.2)
            for li, line in enumerate(d_lines):
                c.drawString(left + 95, y - 8 - li * 10.2, line)
            y -= max(14.0, len(d_lines) * 10.2 + 4.0)
        y -= 8

    # Subjects and teachers (class only)
    if entity.kind == "class" and entity.subjects:
        _section_title("Disciplinas e professores")
        col1_w = width * 0.56
        c.setFillColor(_FILL_SOFT)
        c.rect(left, y - 13, width, 13, stroke=0, fill=1)
        c.setFillColor(_INK)
        c.setFont(_FONT_BOLD, 7.6)
        c.drawString(left + 6, y - 9.5, "Disciplina")
        c.drawString(left + col1_w + 6, y - 9.5, "Professor")
        y -= 15

        for idx, item in enumerate(entity.subjects):
            subj_lines = measurer.wrap_always(item.subject_name, _FONT_REGULAR, 7.8, col1_w - 12)
            teach_lines = measurer.wrap_always(
                item.teacher_name, _FONT_REGULAR, 7.8, width - col1_w - 12
            )
            row_lines = max(len(subj_lines), len(teach_lines))
            row_h = max(13.0, row_lines * 9.8 + 4.0)
            if y - row_h < _MARGIN_BOTTOM + 24:
                _draw_page_footer(c, entity.name, page_number)
                c.showPage()
                page_number += 1
                y = _draw_page_header(
                    c,
                    measurer,
                    request,
                    entity,
                    chunk_start,
                    chunk_end,
                    "Informação complementar (cont.)",
                )
                y -= 6
            if idx % 2 == 1:
                c.setFillColor(_FILL_CANCELLED)
                c.rect(left, y - row_h, width, row_h, stroke=0, fill=1)
            c.setStrokeColor(_GRID_LINE)
            c.setLineWidth(0.35)
            c.line(left, y - row_h, left + width, y - row_h)

            c.setFillColor(_INK)
            c.setFont(_FONT_REGULAR, 7.8)
            for li, line in enumerate(subj_lines):
                c.drawString(left + 6, y - 9.5 - li * 9.8, line)
            for li, line in enumerate(teach_lines):
                c.drawString(left + col1_w + 6, y - 9.5 - li * 9.8, line)
            y -= row_h
        y -= 12

    # Holidays and breaks
    _section_title("Feriados e pausas neste período")
    if not holidays:
        c.setFillColor(_MUTED)
        c.setFont(_FONT_REGULAR, 7.8)
        c.drawString(left, y - 8, "Sem feriados nem pausas registadas neste período.")
        y -= 16
    else:
        holiday_name_w = width - 114
        for entry in holidays:
            name_lines = measurer.wrap_always(entry.name, _FONT_REGULAR, 7.8, holiday_name_w)
            row_h = max(13.0, len(name_lines) * 9.8 + 3.0)
            if y - row_h < _MARGIN_BOTTOM + 24:
                _draw_page_footer(c, entity.name, page_number)
                c.showPage()
                page_number += 1
                y = _draw_page_header(
                    c,
                    measurer,
                    request,
                    entity,
                    chunk_start,
                    chunk_end,
                    "Informação complementar (cont.)",
                )
                y -= 6
            when = (
                _fmt_date(entry.start_date)
                if entry.start_date == entry.end_date
                else f"{_fmt_date(entry.start_date)} a {_fmt_date(entry.end_date)}"
            )
            c.setFillColor(_INK)
            c.setFont(_FONT_MEDIUM, 7.8)
            c.drawString(left, y - 8, when)
            c.setFont(_FONT_REGULAR, 7.8)
            for li, line in enumerate(name_lines):
                c.drawString(left + 110, y - 8 - li * 9.8, line)
            y -= row_h
    y -= 10

    # Legend for long names moved out of grid cells
    if legend.entries:
        if y - 28 < _MARGIN_BOTTOM + 24:
            _draw_page_footer(c, entity.name, page_number)
            c.showPage()
            page_number += 1
            y = _draw_page_header(
                c,
                measurer,
                request,
                entity,
                chunk_start,
                chunk_end,
                "Informação complementar (cont.)",
            )
            y -= 6
        _section_title("Legenda (nomes completos)")
        for number, full_text in legend.entries:
            lines = measurer.wrap_always(full_text, _FONT_REGULAR, 7.8, width - 32)
            row_h = max(12.0, len(lines) * 9.8 + 2.0)
            if y - row_h < _MARGIN_BOTTOM + 24:
                _draw_page_footer(c, entity.name, page_number)
                c.showPage()
                page_number += 1
                y = _draw_page_header(
                    c,
                    measurer,
                    request,
                    entity,
                    chunk_start,
                    chunk_end,
                    "Informação complementar (cont.)",
                )
                y -= 6
            c.setFillColor(_INK)
            c.setFont(_FONT_BOLD, 7.8)
            c.drawString(left, y - 8, f"[{number}]")
            c.setFont(_FONT_REGULAR, 7.8)
            for li, line in enumerate(lines):
                c.drawString(left + 26, y - 8 - li * 9.8, line)
            y -= row_h

    _draw_page_footer(c, entity.name, page_number)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def render_timetables_pdf(request: TimetablePdfRequest) -> bytes:
    """Render one A4 portrait PDF containing all requested entities (pure & deterministic)."""
    _ensure_fonts()
    buf = io.BytesIO()
    c = Canvas(buf, pagesize=A4, invariant=1, pageCompression=1)
    c.setTitle(f"Horários — {request.school_name}")
    c.setAuthor(request.school_name)

    measurer = _TextMeasurer()
    mondays = _week_mondays(request.date_from, request.date_to)
    chunks = _chunk_mondays(mondays, size=4)
    left = _MARGIN_X
    content_w = _PAGE_W - 2 * _MARGIN_X
    page_number = 0

    for entity in request.entities:
        merged_blocks = _merge_consecutive_blocks(entity.blocks)
        for chunk in chunks:
            chunk_start = max(request.date_from, chunk[0])
            chunk_end = min(request.date_to, chunk[-1] + timedelta(days=6))

            chunk_blocks = [b for b in merged_blocks if chunk_start <= b.school_date <= chunk_end]
            has_saturday = any(b.school_date.weekday() == 5 for b in chunk_blocks)
            num_days = 6 if has_saturday else 5
            bands = _build_time_bands(request.grid_times, chunk_blocks)
            holidays = _holidays_for_range(request.holidays, chunk_start, chunk_end)

            blocks_by_day: dict[date, list[TimetableBlock]] = {}
            for block in chunk_blocks:
                blocks_by_day.setdefault(block.school_date, []).append(block)

            legend = _Legend()

            # Page 1: up to 4 stacked weekly grids
            page_number += 1
            body_top = _draw_page_header(
                c, measurer, request, entity, chunk_start, chunk_end, "Horário semanal"
            )
            avail_h = body_top - (_MARGIN_BOTTOM + _FOOTER_H)
            num_weeks = len(chunk)
            week_h = (avail_h - _WEEK_GAP * (num_weeks - 1)) / num_weeks
            for w_idx, monday in enumerate(chunk):
                wy_top = body_top - w_idx * (week_h + _WEEK_GAP)
                _draw_week_grid(
                    c,
                    measurer,
                    legend,
                    entity,
                    request,
                    monday,
                    num_days,
                    bands,
                    blocks_by_day,
                    holidays,
                    left,
                    wy_top,
                    content_w,
                    week_h,
                )
            _draw_page_footer(c, entity.name, page_number)
            c.showPage()

            # Page 2: complementary info + holidays + legend
            page_number += 1
            _draw_info_page(
                c, measurer, request, entity, chunk_start, chunk_end, holidays, legend, page_number
            )
            c.showPage()

    if page_number == 0:
        c.showPage()
    c.save()
    return buf.getvalue()


def safe_pdf_filename(name: str, used: set[str]) -> str:
    """Sanitize a filename and deduplicate collisions case-insensitively with `` (N)``."""
    cleaned = _UNSAFE_FILENAME_RE.sub("_", name)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip(" .")
    stem = cleaned or "horario"
    candidate = f"{stem}.pdf"
    if candidate.casefold() not in used:
        used.add(candidate.casefold())
        return candidate
    counter = 2
    while True:
        candidate = f"{stem} ({counter}).pdf"
        if candidate.casefold() not in used:
            used.add(candidate.casefold())
            return candidate
        counter += 1


def build_pdfs_zip(files: Sequence[tuple[str, bytes]]) -> bytes:
    """Pack ``(display_name, pdf_bytes)`` pairs into a deterministic ZIP archive."""
    buf = io.BytesIO()
    used: set[str] = set()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for display_name, payload in files:
            filename = safe_pdf_filename(display_name, used)
            info = zipfile.ZipInfo(filename=filename, date_time=_ZIP_FIXED_DT)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, payload)
    return buf.getvalue()
