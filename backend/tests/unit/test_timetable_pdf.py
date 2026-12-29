"""Unit tests for the pure A4 timetable PDF generator and ZIP builder (Phase 6, Func. 5b)."""

from __future__ import annotations

import io
import re
import time as perf_time
import zipfile
from datetime import date, time, timedelta

import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

from app.exports import (
    HolidayEntry,
    SubjectTeacherEntry,
    TimetableBlock,
    TimetableEntity,
    TimetablePdfRequest,
    build_pdfs_zip,
    render_timetables_pdf,
    safe_pdf_filename,
)

# ---------------------------------------------------------------------------
# Minimal PDF parser (no pypdf dependency): page count + Unicode text per page
# ---------------------------------------------------------------------------

_OBJ_RE = re.compile(rb"(\d+)\s+0\s+obj\b(.*?)\bendobj\b", re.S)
_STREAM_RE = re.compile(rb"stream\r?\n(.*?)\r?\n?endstream", re.S)
_CMAP_BFCHAR_RE = re.compile(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>")
_CMAP_BFRANGE_RE = re.compile(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>")
_PAGE_REF_RE = re.compile(rb"/Type\s*/Page\b(?!s)")
_HEX_STR_RE = re.compile(rb"<([0-9A-Fa-f]+)>")
_LIT_STR_RE = re.compile(rb"\((?:\\.|[^\\()])*\)")
_FONT_OP_RE = re.compile(rb"/([A-Za-z0-9_+.-]+)\s+[\d.]+\s+Tf\b")


def _extract_objects(pdf_bytes: bytes) -> dict[int, bytes]:
    return {int(m.group(1)): m.group(2) for m in _OBJ_RE.finditer(pdf_bytes)}


def _decompress_stream(obj_body: bytes) -> bytes | None:
    start = re.search(rb"stream\r?\n", obj_body)
    if not start:
        return None
    length_match = re.search(rb"/Length\s+(\d+)\b", obj_body[: start.start()])
    if length_match:
        raw = obj_body[start.end() : start.end() + int(length_match.group(1))]
    else:
        match = _STREAM_RE.search(obj_body)
        if not match:
            return None
        raw = match.group(1)
    if b"/ASCII85Decode" in obj_body:
        import base64

        raw = base64.a85decode(raw.strip(), adobe=True)
    if b"/FlateDecode" in obj_body:
        import zlib

        return zlib.decompress(raw)
    return raw


def _parse_tounicode_cmap(data: bytes) -> dict[int, str]:
    mapping: dict[int, str] = {}
    for block in re.finditer(rb"beginbfrange(.*?)endbfrange", data, re.S):
        for m in _CMAP_BFRANGE_RE.finditer(block.group(1)):
            start = int(m.group(1), 16)
            end = int(m.group(2), 16)
            dst = int(m.group(3), 16)
            for offset in range(end - start + 1):
                mapping[start + offset] = chr(dst + offset)
    for block in re.finditer(rb"beginbfchar(.*?)endbfchar", data, re.S):
        for m in _CMAP_BFCHAR_RE.finditer(block.group(1)):
            src = int(m.group(1), 16)
            dst_bytes = bytes.fromhex(m.group(2).decode("ascii"))
            mapping[src] = dst_bytes.decode("utf-16-be")
    return mapping


def _decode_pdf_literal(raw: bytes) -> str:
    inner = raw[1:-1]
    out = bytearray()
    i = 0
    while i < len(inner):
        b = inner[i]
        if b == ord("\\") and i + 1 < len(inner):
            nxt = inner[i + 1]
            if nxt in b"()\\":
                out.append(nxt)
                i += 2
            elif nxt == ord("n"):
                out.append(10)
                i += 2
            elif nxt == ord("r"):
                out.append(13)
                i += 2
            elif nxt == ord("t"):
                out.append(9)
                i += 2
            elif 48 <= nxt <= 55:
                oct_digits = inner[i + 1 : i + 4]
                digits = b""
                for d in oct_digits:
                    if 48 <= d <= 55:
                        digits += bytes([d])
                    else:
                        break
                out.append(int(digits, 8))
                i += 1 + len(digits)
            else:
                out.append(nxt)
                i += 2
        else:
            out.append(b)
            i += 1
    return out.decode("latin-1")


def _extract_page_texts(pdf_bytes: bytes) -> list[str]:
    objects = _extract_objects(pdf_bytes)
    font_cmaps: dict[int, dict[int, str]] = {}
    for obj_id, body in objects.items():
        if b"/ToUnicode" in body:
            ref = re.search(rb"/ToUnicode\s+(\d+)\s+0\s+R", body)
            if ref:
                tu_stream = _decompress_stream(objects.get(int(ref.group(1)), b""))
                if tu_stream:
                    font_cmaps[obj_id] = _parse_tounicode_cmap(tu_stream)

    def _decode_content(content: bytes, font_map: dict[bytes, int]) -> str:
        active_cmap: dict[int, str] | None = None
        parts: list[str] = []
        token_re = re.compile(
            rb"/([A-Za-z0-9_+.-]+)\s+[\d.]+\s+Tf\b|\((?:\\.|[^\\()])*\)|<([0-9A-Fa-f]+)>"
        )
        for m in token_re.finditer(content):
            if m.group(1) is not None:
                f_obj = font_map.get(m.group(1))
                active_cmap = font_cmaps.get(f_obj) if f_obj is not None else None
            elif m.group(2) is not None:
                raw_hex = bytes.fromhex(m.group(2).decode("ascii"))
                if active_cmap:
                    chars = [
                        active_cmap.get(code, chr(code))
                        for code in (
                            int.from_bytes(raw_hex[i : i + 2], "big")
                            for i in range(0, len(raw_hex), 2)
                        )
                    ]
                    parts.append("".join(chars))
                else:
                    parts.append(raw_hex.decode("latin-1", errors="replace"))
            else:
                lit = _decode_pdf_literal(m.group(0))
                if active_cmap:
                    parts.append("".join(active_cmap.get(ord(ch), ch) for ch in lit))
                else:
                    parts.append(lit)
        return "\n".join(parts)

    pages: list[str] = []
    # ReportLab writes /Type /Page objects in document order inside /Kids.
    ordered_ids: list[int] = []
    for body in objects.values():
        if b"/Type /Pages" in body:
            kids = re.search(rb"/Kids\s*\[(.*?)\]", body, re.S)
            if kids:
                ordered_ids = [int(x) for x in re.findall(rb"(\d+)\s+0\s+R", kids.group(1))]
                break
    if not ordered_ids:
        ordered_ids = sorted(objects)
    for obj_id in ordered_ids:
        body = objects.get(obj_id, b"")
        if not _PAGE_REF_RE.search(body):
            continue
        # Map resource font names -> font object IDs
        font_map: dict[bytes, int] = {}
        res_ref = re.search(rb"/Resources\s+(\d+)\s+0\s+R", body)
        res_body = objects.get(int(res_ref.group(1)), b"") if res_ref else body
        font_dict_ref = re.search(rb"/Font\s+(\d+)\s+0\s+R", res_body)
        font_dict_body = (
            objects.get(int(font_dict_ref.group(1)), b"") if font_dict_ref else res_body
        )
        for fm in re.finditer(rb"/([A-Za-z0-9_+.-]+)\s+(\d+)\s+0\s+R", font_dict_body):
            font_map[fm.group(1)] = int(fm.group(2))

        contents_ref = re.search(rb"/Contents\s+(\d+)\s+0\s+R", body)
        if contents_ref:
            stream = _decompress_stream(objects.get(int(contents_ref.group(1)), b"")) or b""
            pages.append(_decode_content(stream, font_map))
        else:
            pages.append("")
    return pages


def _count_pages(pdf_bytes: bytes) -> int:
    return len(_PAGE_REF_RE.findall(pdf_bytes))


def _sample_class_entity(
    entity_id: int,
    name: str,
    monday: date,
    weeks: int = 4,
    *,
    building: str | None = "Edifício Principal",
    include_saturday: bool = False,
) -> TimetableEntity:
    blocks: list[TimetableBlock] = []
    for w in range(weeks):
        base = monday + timedelta(days=7 * w)
        for day_offset in range(5):
            day = base + timedelta(days=day_offset)
            blocks.append(
                TimetableBlock(
                    school_date=day,
                    start_time=time(8, 30),
                    end_time=time(9, 30),
                    subject_name="Português",
                    teacher_name="Prof. Rui Costa",
                    class_names=(name,),
                    room_name="Sala 101",
                    building_name=building,
                )
            )
            blocks.append(
                TimetableBlock(
                    school_date=day,
                    start_time=time(9, 30),
                    end_time=time(10, 30),
                    subject_name="Português",
                    teacher_name="Prof. Rui Costa",
                    class_names=(name,),
                    room_name="Sala 101",
                    building_name=building,
                )
            )
            blocks.append(
                TimetableBlock(
                    school_date=day,
                    start_time=time(10, 45),
                    end_time=time(11, 45),
                    subject_name="Matemática",
                    teacher_name="Prof. Inês Dias",
                    class_names=(name,),
                    room_name="Sala 202",
                    building_name=building,
                )
            )
        if include_saturday:
            blocks.append(
                TimetableBlock(
                    school_date=base + timedelta(days=5),
                    start_time=time(9, 0),
                    end_time=time(10, 0),
                    subject_name="Oficina",
                    teacher_name="Prof. Rui Costa",
                    class_names=(name,),
                    room_name="Lab 1",
                    building_name=building,
                )
            )
    return TimetableEntity(
        entity_id=entity_id,
        kind="class",
        name=name,
        blocks=tuple(blocks),
        subjects=(
            SubjectTeacherEntry(subject_name="Português", teacher_name="Prof. Rui Costa"),
            SubjectTeacherEntry(subject_name="Matemática", teacher_name="Prof. Inês Dias"),
        ),
        class_director_name="Prof. Rui Costa",
        course_director_name="Prof. Marta Sousa",
    )


def _sample_teacher_entity(
    entity_id: int,
    name: str,
    monday: date,
    weeks: int = 4,
    *,
    building: str | None = "Edifício Principal",
) -> TimetableEntity:
    blocks: list[TimetableBlock] = []
    for w in range(weeks):
        base = monday + timedelta(days=7 * w)
        for day_offset in range(5):
            day = base + timedelta(days=day_offset)
            blocks.append(
                TimetableBlock(
                    school_date=day,
                    start_time=time(8, 30),
                    end_time=time(9, 30),
                    subject_name="Português",
                    teacher_name=name,
                    class_names=("10.º A",),
                    room_name="Sala 101",
                    building_name=building,
                )
            )
        blocks.append(
            TimetableBlock(
                school_date=base + timedelta(days=2),
                start_time=time(11, 0),
                end_time=time(12, 0),
                subject_name="Direção de turma",
                teacher_name=name,
                class_names=(),
                room_name="Gabinete 1",
                building_name=building,
                kind="role",
                label="Direção de turma",
            )
        )
        blocks.append(
            TimetableBlock(
                school_date=base + timedelta(days=3),
                start_time=time(14, 0),
                end_time=time(15, 0),
                subject_name="Conselho pedagógico",
                teacher_name=name,
                class_names=(),
                room_name="Sala Reuniões",
                building_name=building,
                kind="meeting",
                label="Conselho pedagógico",
            )
        )
    return TimetableEntity(
        entity_id=entity_id,
        kind="teacher",
        name=name,
        blocks=tuple(blocks),
    )


# ---------------------------------------------------------------------------
# W16 / F6-I05: Deterministic bytes
# ---------------------------------------------------------------------------


def test_w16_identical_requests_produce_identical_bytes():
    monday = date(2027, 1, 4)
    req = TimetablePdfRequest(
        school_name="Escola Exemplo",
        date_from=monday,
        date_to=monday + timedelta(days=27),
        revision=12,
        issued_date=date(2027, 1, 2),
        entities=(_sample_class_entity(1, "10.º A", monday),),
    )
    first = render_timetables_pdf(req)
    second = render_timetables_pdf(req)
    assert first.startswith(b"%PDF-")
    assert first == second


# ---------------------------------------------------------------------------
# F6-D24 / F6-D29 / C10 / F6-R14: Page counts and performance
# ---------------------------------------------------------------------------


def test_f6_d24_d29_page_counts_for_4_and_5_weeks():
    monday = date(2027, 1, 4)
    req_4 = TimetablePdfRequest(
        school_name="Escola Exemplo",
        date_from=monday,
        date_to=monday + timedelta(days=27),
        revision=1,
        issued_date=date(2027, 1, 2),
        entities=(_sample_class_entity(1, "10.º A", monday, weeks=4),),
    )
    assert _count_pages(render_timetables_pdf(req_4)) == 2

    req_5 = TimetablePdfRequest(
        school_name="Escola Exemplo",
        date_from=monday,
        date_to=monday + timedelta(days=34),
        revision=1,
        issued_date=date(2027, 1, 2),
        entities=(_sample_class_entity(1, "10.º A", monday, weeks=5),),
    )
    assert _count_pages(render_timetables_pdf(req_5)) == 4


def test_c10_f6_r14_36_classes_and_65_teachers_4_weeks_under_10s():
    monday = date(2027, 1, 4)
    classes = tuple(_sample_class_entity(i, f"Turma {i:02d}", monday) for i in range(1, 37))
    teachers = tuple(_sample_teacher_entity(i, f"Professor {i:02d}", monday) for i in range(1, 66))

    start = perf_time.monotonic()
    classes_pdf = render_timetables_pdf(
        TimetablePdfRequest(
            school_name="Escola Exemplo",
            date_from=monday,
            date_to=monday + timedelta(days=27),
            revision=12,
            issued_date=date(2027, 1, 2),
            entities=classes,
        )
    )
    teachers_pdf = render_timetables_pdf(
        TimetablePdfRequest(
            school_name="Escola Exemplo",
            date_from=monday,
            date_to=monday + timedelta(days=27),
            revision=12,
            issued_date=date(2027, 1, 2),
            entities=teachers,
        )
    )
    elapsed = perf_time.monotonic() - start

    assert _count_pages(classes_pdf) == 72
    assert _count_pages(teachers_pdf) == 130
    assert elapsed < 10.0, f"PDF generation took {elapsed:.2f}s (limit 10s)"


# ---------------------------------------------------------------------------
# F6-R11: DST keeps exact local time
# ---------------------------------------------------------------------------


def test_f6_r11_dst_transition_keeps_local_times():
    monday = date(2027, 3, 22)
    dst_monday = date(2027, 3, 29)
    entity = TimetableEntity(
        entity_id=1,
        kind="class",
        name="10.º A",
        blocks=(
            TimetableBlock(
                school_date=date(2027, 3, 26),
                start_time=time(9, 0),
                end_time=time(10, 0),
                subject_name="Português",
                teacher_name="Prof. Ana",
                class_names=("10.º A",),
                room_name="Sala 1",
            ),
            TimetableBlock(
                school_date=dst_monday,
                start_time=time(9, 0),
                end_time=time(10, 0),
                subject_name="Matemática",
                teacher_name="Prof. Rui",
                class_names=("10.º A",),
                room_name="Sala 2",
            ),
        ),
    )
    pdf = render_timetables_pdf(
        TimetablePdfRequest(
            school_name="Escola Exemplo",
            date_from=monday,
            date_to=date(2027, 4, 2),
            revision=4,
            issued_date=date(2027, 3, 20),
            entities=(entity,),
        )
    )
    texts = _extract_page_texts(pdf)
    assert "09:00" in texts[0]
    assert "10:00" in texts[0]
    assert "08:00" not in texts[0]


# ---------------------------------------------------------------------------
# F6-R12 / FCT & F6-R13 / Holiday
# ---------------------------------------------------------------------------


def test_f6_r12_full_period_fct_class_is_included_and_labelled():
    monday = date(2027, 1, 4)
    fct_days = frozenset(monday + timedelta(days=i) for i in range(28))
    entity = TimetableEntity(
        entity_id=9,
        kind="class",
        name="12.º FCT",
        blocks=(),
        internship_dates=fct_days,
    )
    pdf = render_timetables_pdf(
        TimetablePdfRequest(
            school_name="Escola Exemplo",
            date_from=monday,
            date_to=monday + timedelta(days=27),
            revision=3,
            issued_date=date(2027, 1, 2),
            entities=(entity,),
        )
    )
    assert _count_pages(pdf) == 2
    texts = _extract_page_texts(pdf)
    assert "12.º FCT" in texts[0]
    assert "FCT" in texts[0]


def test_f6_r13_holiday_appears_on_grid_and_page_2():
    monday = date(2027, 1, 4)
    pdf = render_timetables_pdf(
        TimetablePdfRequest(
            school_name="Escola Exemplo",
            date_from=monday,
            date_to=monday + timedelta(days=6),
            revision=2,
            issued_date=date(2027, 1, 2),
            holidays=(
                HolidayEntry(
                    name="Dia de Teste",
                    start_date=monday + timedelta(days=2),
                    end_date=monday + timedelta(days=2),
                ),
            ),
            entities=(_sample_class_entity(1, "10.º A", monday, weeks=1),),
        )
    )
    texts = _extract_page_texts(pdf)
    assert "Dia de Teste" in texts[0]
    assert "Dia de Teste" in texts[1]


# ---------------------------------------------------------------------------
# F6-R15 / C11: Long subject name gets numbered legend instead of truncation
# ---------------------------------------------------------------------------


def test_f6_r15_long_subject_name_uses_numbered_legend_and_never_truncates():
    monday = date(2027, 1, 4)
    long_name = "Tecnologias de Informação e Comunicação Aplicadas à Indústria"
    assert len(long_name) >= 60
    # Realistic 8-slot school day so 1-hour cells are compact (~18pt tall)
    grid_times = tuple((time(8 + h, 0), time(9 + h, 0)) for h in (0, 1, 2, 3, 5, 6, 7, 8))
    entity = TimetableEntity(
        entity_id=1,
        kind="class",
        name="10.º A",
        blocks=(
            TimetableBlock(
                school_date=monday,
                start_time=time(8, 0),
                end_time=time(9, 0),
                subject_name=long_name,
                teacher_name="Prof. Rui Costa",
                class_names=("10.º A",),
                room_name="Lab Informática 1",
            ),
        ),
        subjects=(SubjectTeacherEntry(subject_name=long_name, teacher_name="Prof. Rui Costa"),),
    )
    pdf = render_timetables_pdf(
        TimetablePdfRequest(
            school_name="Escola Exemplo",
            date_from=monday,
            date_to=monday + timedelta(days=27),
            revision=1,
            issued_date=date(2027, 1, 2),
            grid_times=grid_times,
            entities=(entity,),
        )
    )
    texts = _extract_page_texts(pdf)
    assert "[1]" in texts[0]
    assert "Legenda (nomes completos)" in texts[1]
    legend_section = texts[1].split("Legenda (nomes completos)", 1)[1]
    assert "[1]" in legend_section
    assert long_name in " ".join(legend_section.split())
    assert "…" not in texts[0]
    assert "…" not in texts[1]


def test_review_faults_overlapping_groups_and_concurrent_merge():
    monday = date(2027, 1, 4)
    entity = TimetableEntity(
        entity_id=1,
        kind="class",
        name="10.º A",
        blocks=(
            TimetableBlock(
                school_date=monday,
                start_time=time(9, 0),
                end_time=time(10, 0),
                subject_name="TURNO_A_TIC",
                teacher_name="Prof. A",
                class_names=("10.º A",),
                room_name="Lab 1",
                kind="group",
            ),
            TimetableBlock(
                school_date=monday,
                start_time=time(9, 0),
                end_time=time(10, 0),
                subject_name="TURNO_B_OFICINA",
                teacher_name="Prof. B",
                class_names=("10.º A",),
                room_name="Lab 2",
                kind="group",
            ),
            # Concurrent merge: A runs 10:00-11:00 and 11:00-12:00 with B at 10:00-11:00
            TimetableBlock(
                school_date=monday,
                start_time=time(10, 0),
                end_time=time(11, 0),
                subject_name="MERGE_A",
                teacher_name="Prof. C",
                class_names=("10.º A",),
                room_name="Sala 3",
            ),
            TimetableBlock(
                school_date=monday,
                start_time=time(10, 0),
                end_time=time(11, 0),
                subject_name="OTHER_B",
                teacher_name="Prof. D",
                class_names=("10.º A",),
                room_name="Sala 4",
            ),
            TimetableBlock(
                school_date=monday,
                start_time=time(11, 0),
                end_time=time(12, 0),
                subject_name="MERGE_A",
                teacher_name="Prof. C",
                class_names=("10.º A",),
                room_name="Sala 3",
            ),
        ),
    )
    pdf = render_timetables_pdf(
        TimetablePdfRequest(
            school_name="Escola Exemplo",
            date_from=monday,
            date_to=monday + timedelta(days=4),
            revision=1,
            issued_date=date(2027, 1, 2),
            entities=(entity,),
        )
    )
    texts = _extract_page_texts(pdf)
    page1, page2 = texts[0], texts[1]
    # Both simultaneous group blocks are rendered side-by-side (different x coordinates);
    # the narrow half-width lane may put the label into the page-2 legend instead of truncating.
    assert "TURNO_A_TIC" in page1 or "TURNO_A_TIC" in page2
    assert "TURNO_B_OFICINA" in page1 or "TURNO_B_OFICINA" in page2
    assert "Prof. A" in page1
    assert "Prof. B" in page1
    # Check simultaneous group blocks sit in distinct side-by-side horizontal lanes
    raw_rects = _extract_page_rects(pdf, 0)
    top_band_rects = [
        (round(x, 1), round(w, 1))
        for x, y, w, h in raw_rects
        if abs(y - raw_rects[0][1]) < 1.0 or w < 60.0
    ]
    assert len({x for x, _w in top_band_rects}) >= 2
    assert len(raw_rects) == len(
        {(round(x, 1), round(y, 1), round(w, 1), round(h, 1)) for x, y, w, h in raw_rects}
    )
    # MERGE_A merges across concurrent OTHER_B into one block
    assert page1.count("MERGE_A") == 1


def _extract_page_rects(
    pdf_bytes: bytes, page_index: int
) -> list[tuple[float, float, float, float]]:
    objects = _extract_objects(pdf_bytes)
    ordered_ids: list[int] = []
    for body in objects.values():
        if b"/Type /Pages" in body:
            kids = re.search(rb"/Kids\s*\[(.*?)\]", body, re.S)
            if kids:
                ordered_ids = [int(x) for x in re.findall(rb"(\d+)\s+0\s+R", kids.group(1))]
                break
    body = objects[ordered_ids[page_index]]
    contents_ref = re.search(rb"/Contents\s+(\d+)\s+0\s+R", body)
    stream = _decompress_stream(objects[int(contents_ref.group(1))]) or b""
    rects = []
    for m in re.finditer(rb"([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+re\s+B\b", stream):
        rects.append(tuple(float(m.group(i)) for i in range(1, 5)))
    return rects


def test_review_faults_legend_no_orphans_and_cancelled_role_meeting():
    monday = date(2027, 1, 4)
    grid_times = tuple((time(8 + i, 0), time(9 + i, 0)) for i in range(12))
    blocks = [
        TimetableBlock(
            school_date=monday,
            start_time=time(8, 0),
            end_time=time(9, 0),
            subject_name="Matematica Aplicada a Gestao",
            teacher_name="Prof. Maria da Conceicao Almeida",
            class_names=("10.º A",),
            room_name="Lab 1",
        ),
        TimetableBlock(
            school_date=monday + timedelta(days=5),  # Saturday forces 6 columns (narrower)
            start_time=time(9, 0),
            end_time=time(10, 0),
            subject_name="Oficina",
            teacher_name="Prof. Rui",
            class_names=("10.º A",),
            room_name="Sala 2",
        ),
        TimetableBlock(
            school_date=monday + timedelta(days=1),
            start_time=time(10, 0),
            end_time=time(11, 0),
            subject_name="Conselho Pedagógico",
            teacher_name="Prof. Rui",
            kind="meeting",
            label="Conselho Pedagógico",
            cancelled=True,
        ),
        TimetableBlock(
            school_date=monday + timedelta(days=2),
            start_time=time(10, 0),
            end_time=time(11, 0),
            subject_name="Direção de Turma",
            teacher_name="Prof. Rui",
            kind="role",
            label="Direção de Turma",
            cancelled=True,
        ),
    ]
    pdf = render_timetables_pdf(
        TimetablePdfRequest(
            school_name="Escola Exemplo",
            date_from=monday,
            date_to=monday + timedelta(days=27),
            revision=1,
            issued_date=date(2027, 1, 2),
            grid_times=grid_times,
            entities=(TimetableEntity(1, "class", "10.º A", tuple(blocks)),),
        )
    )
    texts = _extract_page_texts(pdf)
    # Every [N] in page 2 legend MUST appear in page 1 (zero orphaned markers)
    assert "Legenda (nomes completos)" in texts[1]
    legend_part = texts[1].split("Legenda (nomes completos)", 1)[1]
    for marker in re.findall(r"\[\d+\]", legend_part):
        assert marker in texts[0], f"Orphaned legend marker {marker} missing on page 1"
    # Cancelled meeting & role must explicitly say Sem aula (in cell or its legend entry)
    assert (texts[0] + "\n" + legend_part).count("Sem aula") >= 2
    # Class line order: subject before teacher on the lesson entry
    idx_subj = legend_part.find("Matematica")
    idx_teacher = legend_part.find("Prof. Maria")
    assert 0 <= idx_subj < idx_teacher


def test_review_round2_5_overlapping_groups_no_orphaned_legend_entries():
    monday = date(2027, 1, 4)
    grid_times = tuple((time(8 + i, 0), time(9 + i, 0)) for i in range(12))
    blocks = tuple(
        TimetableBlock(
            school_date=monday,
            start_time=time(8, 0),
            end_time=time(9, 0),
            subject_name=f"Disciplina Muito Longa do Turno {i}",
            teacher_name=f"Prof. Nome Completo {i}",
            class_names=("10.º A",),
            room_name=f"Sala {i}",
            kind="group",
        )
        for i in range(1, 6)
    )
    pdf = render_timetables_pdf(
        TimetablePdfRequest(
            school_name="Escola Exemplo",
            date_from=monday,
            date_to=monday + timedelta(days=27),
            revision=1,
            issued_date=date(2027, 1, 2),
            grid_times=grid_times,
            entities=(TimetableEntity(1, "class", "10.º A", blocks),),
        )
    )
    texts = _extract_page_texts(pdf)
    assert "Legenda (nomes completos)" in texts[1]
    legend_part = texts[1].split("Legenda (nomes completos)", 1)[1]
    page1_markers = set(re.findall(r"\[\d+\]", texts[0]))
    page2_markers = set(re.findall(r"\[\d+\]", legend_part))
    assert page2_markers == page1_markers
    assert len(page2_markers) == 5


def test_review_faults_mid_week_clipping_and_teacher_page_2():
    monday = date(2027, 1, 4)
    entity = TimetableEntity(
        entity_id=2,
        kind="teacher",
        name="Prof. Ana",
        blocks=(
            TimetableBlock(
                school_date=monday,  # outside [Wed, Fri]
                start_time=time(9, 0),
                end_time=time(10, 0),
                subject_name="OUTSIDE_MON",
                teacher_name="Prof. Ana",
                class_names=("10.º A",),
            ),
            TimetableBlock(
                school_date=monday + timedelta(days=2),  # Wednesday inside
                start_time=time(9, 0),
                end_time=time(10, 0),
                subject_name="INSIDE_WED",
                teacher_name="Prof. Ana",
                class_names=("10.º A",),
            ),
            TimetableBlock(
                school_date=monday + timedelta(days=5),  # Saturday outside
                start_time=time(9, 0),
                end_time=time(10, 0),
                subject_name="OUTSIDE_SAT",
                teacher_name="Prof. Ana",
                class_names=("10.º A",),
            ),
        ),
        subjects=(SubjectTeacherEntry("SHOULD_NOT_SHOW", "Prof. Ana"),),
        class_director_name="DIRECTOR_SHOULD_NOT_SHOW",
    )
    pdf = render_timetables_pdf(
        TimetablePdfRequest(
            school_name="Escola Exemplo",
            date_from=date(2027, 1, 6),  # Wed
            date_to=date(2027, 1, 8),  # Fri
            revision=1,
            issued_date=date(2027, 1, 2),
            holidays=(
                HolidayEntry("FERIADO_FORA", date(2027, 1, 5), date(2027, 1, 5)),
                HolidayEntry("FERIADO_DENTRO", date(2027, 1, 7), date(2027, 1, 7)),
            ),
            entities=(entity,),
        )
    )
    texts = _extract_page_texts(pdf)
    assert "INSIDE_WED" in texts[0]
    assert "OUTSIDE_MON" not in texts[0]
    assert "OUTSIDE_SAT" not in texts[0]
    assert "Sáb" not in texts[0]
    assert "FERIADO_FORA" not in texts[0]
    assert "FERIADO_FORA" not in texts[1]
    assert "FERIADO_DENTRO" in texts[0]
    assert "FERIADO_DENTRO" in texts[1]
    # Teacher page 2 omits subjects table and directors
    assert "SHOULD_NOT_SHOW" not in texts[1]
    assert "DIRECTOR_SHOULD_NOT_SHOW" not in texts[1]


def test_review_faults_page_2_wraps_oversized_single_word_token():
    monday = date(2027, 1, 4)
    giant_token = "X" * 140
    giant_holiday = "Feriado_" + "Y" * 140
    entity = TimetableEntity(
        entity_id=1,
        kind="class",
        name="10.º A",
        blocks=(
            TimetableBlock(
                school_date=monday,
                start_time=time(9, 0),
                end_time=time(10, 0),
                subject_name=giant_token,
                teacher_name="Prof. Rui",
                class_names=("10.º A",),
                room_name="Sala 1",
            ),
        ),
        subjects=(SubjectTeacherEntry(giant_token, "Prof. Rui"),),
    )
    pdf = render_timetables_pdf(
        TimetablePdfRequest(
            school_name="Escola Exemplo",
            date_from=monday,
            date_to=monday + timedelta(days=27),
            revision=1,
            issued_date=date(2027, 1, 2),
            holidays=(
                HolidayEntry(giant_holiday, monday + timedelta(days=1), monday + timedelta(days=1)),
            ),
            entities=(entity,),
        )
    )
    texts = _extract_page_texts(pdf)
    # Oversized single tokens wider than A4 must be split cleanly on page 2 (subjects, holidays, legend)
    assert giant_token not in texts[1]
    assert texts[1].replace("\n", "").count("X") >= 280
    assert giant_holiday not in texts[1]
    assert texts[1].replace("\n", "").count("Y") >= 140


def test_f6_r12_split_week_marks_unpublished_days():
    monday = date(2027, 1, 4)
    pdf = render_timetables_pdf(
        TimetablePdfRequest(
            school_name="Escola Exemplo",
            date_from=monday,
            date_to=monday + timedelta(days=6),
            revision=2,
            issued_date=date(2027, 1, 2),
            published_until=monday + timedelta(days=2),  # Wednesday
            entities=(
                TimetableEntity(
                    entity_id=1,
                    kind="class",
                    name="10.º A",
                    blocks=(
                        TimetableBlock(
                            school_date=monday,
                            start_time=time(9, 0),
                            end_time=time(10, 0),
                            subject_name="Português",
                            teacher_name="Prof. Ana",
                            class_names=("10.º A",),
                            room_name="Sala 1",
                        ),
                    ),
                ),
            ),
        )
    )
    page1 = _extract_page_texts(pdf)[0]
    assert "Português" in page1
    assert "Por publicar" in page1


# ---------------------------------------------------------------------------
# F6-R37: European Unicode letters embedded via IBM Plex Sans TTF
# ---------------------------------------------------------------------------


def test_f6_r37_european_unicode_characters_embedded_and_decoded():
    monday = date(2027, 1, 4)
    teacher_name = "Šárka Kovačić"
    subject_name = "Ação & Coração"
    entity = TimetableEntity(
        entity_id=1,
        kind="class",
        name="10.º A",
        blocks=(
            TimetableBlock(
                school_date=monday,
                start_time=time(9, 0),
                end_time=time(10, 0),
                subject_name=subject_name,
                teacher_name=teacher_name,
                class_names=("10.º A",),
                room_name="Sala 1",
            ),
        ),
        subjects=(SubjectTeacherEntry(subject_name=subject_name, teacher_name=teacher_name),),
    )
    pdf = render_timetables_pdf(
        TimetablePdfRequest(
            school_name="Escola Exemplo",
            date_from=monday,
            date_to=monday + timedelta(days=6),
            revision=5,
            issued_date=date(2027, 1, 2),
            entities=(entity,),
        )
    )
    assert b"/ToUnicode" in pdf
    texts = _extract_page_texts(pdf)
    combined = "\n".join(texts)
    assert teacher_name in combined
    assert subject_name in combined

    # Double-check TTF glyph table directly for all characters
    from pathlib import Path

    font_path = (
        Path(__file__).resolve().parents[2]
        / "app"
        / "exports"
        / "fonts"
        / "IBMPlexSans-Regular.ttf"
    )
    font = TTFont("IBMCheck", str(font_path))
    pdfmetrics.registerFont(font)
    for ch in teacher_name + subject_name:
        if ch != " ":
            assert ord(ch) in font.face.charToGlyph, f"Missing glyph for {ch!r}"


# ---------------------------------------------------------------------------
# F6-R55: Saturday column shown only when needed
# ---------------------------------------------------------------------------


def test_f6_r55_saturday_column_only_when_entity_has_saturday_activity():
    monday = date(2027, 1, 4)
    no_sat = _sample_class_entity(1, "10.º A", monday, weeks=1, include_saturday=False)
    with_sat = _sample_class_entity(2, "10.º B", monday, weeks=1, include_saturday=True)

    pdf_no_sat = render_timetables_pdf(
        TimetablePdfRequest(
            school_name="Escola Exemplo",
            date_from=monday,
            date_to=monday + timedelta(days=6),
            revision=1,
            issued_date=date(2027, 1, 2),
            entities=(no_sat,),
        )
    )
    pdf_with_sat = render_timetables_pdf(
        TimetablePdfRequest(
            school_name="Escola Exemplo",
            date_from=monday,
            date_to=monday + timedelta(days=6),
            revision=1,
            issued_date=date(2027, 1, 2),
            entities=(with_sat,),
        )
    )
    assert "Sáb" not in _extract_page_texts(pdf_no_sat)[0]
    assert "Sáb" in _extract_page_texts(pdf_with_sat)[0]


# ---------------------------------------------------------------------------
# F6-R50: Building name shown only with multiple buildings
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("show_building", [False, True])
def test_f6_r50_building_visibility(show_building: bool):
    monday = date(2027, 1, 4)
    pdf = render_timetables_pdf(
        TimetablePdfRequest(
            school_name="Escola Exemplo",
            date_from=monday,
            date_to=monday + timedelta(days=6),
            revision=1,
            issued_date=date(2027, 1, 2),
            show_building=show_building,
            entities=(
                _sample_class_entity(1, "10.º A", monday, weeks=1, building="Pavilhão Norte"),
            ),
        )
    )
    page1_flat = _extract_page_texts(pdf)[0].replace("\n", " ")
    if show_building:
        assert "Pavilhão Norte" in page1_flat
    else:
        assert "Pavilhão Norte" not in page1_flat


# ---------------------------------------------------------------------------
# W15: Merging consecutive identical lessons, line order, cancelled, roles
# ---------------------------------------------------------------------------


def test_w15_consecutive_blocks_merge_and_teacher_shows_class_room_before_subject():
    monday = date(2027, 1, 4)
    teacher = TimetableEntity(
        entity_id=10,
        kind="teacher",
        name="Prof. Ana Lima",
        blocks=(
            TimetableBlock(
                school_date=monday,
                start_time=time(9, 0),
                end_time=time(10, 0),
                subject_name="Biologia",
                teacher_name="Prof. Ana Lima",
                class_names=("10.º C",),
                room_name="Lab 3",
            ),
            TimetableBlock(
                school_date=monday,
                start_time=time(10, 0),
                end_time=time(11, 0),
                subject_name="Biologia",
                teacher_name="Prof. Ana Lima",
                class_names=("10.º C",),
                room_name="Lab 3",
            ),
            TimetableBlock(
                school_date=monday + timedelta(days=1),
                start_time=time(9, 0),
                end_time=time(10, 0),
                subject_name="Biologia",
                teacher_name="Prof. Ana Lima",
                class_names=("10.º D",),
                room_name="Lab 4",
                cancelled=True,
            ),
            TimetableBlock(
                school_date=monday + timedelta(days=2),
                start_time=time(14, 0),
                end_time=time(15, 0),
                subject_name="Coordenação",
                teacher_name="Prof. Ana Lima",
                kind="protected_role",
                label="Coordenação",
            ),
            TimetableBlock(
                school_date=monday + timedelta(days=3),
                start_time=time(15, 0),
                end_time=time(16, 0),
                subject_name="Reunião de Departamento",
                teacher_name="Prof. Ana Lima",
                kind="meeting",
                label="Reunião de Departamento",
            ),
        ),
    )
    pdf = render_timetables_pdf(
        TimetablePdfRequest(
            school_name="Escola Exemplo",
            date_from=monday,
            date_to=monday + timedelta(days=6),
            revision=7,
            issued_date=date(2027, 1, 2),
            entities=(teacher,),
        )
    )
    page1 = _extract_page_texts(pdf)[0]
    # Merged block prints Biologia only once for Monday 09:00-11:00 (plus once for Tuesday cancelled)
    assert page1.count("10.º C") == 1
    assert "Sem aula" in page1
    assert "Coordenação" in page1
    assert "Reunião de Departamento" in page1
    # Teacher order: class + room appears before subject in the first block
    idx_class = page1.find("10.º C")
    idx_subject = page1.find("Biologia")
    assert 0 <= idx_class < idx_subject
    # Header metadata (F6-D26)
    assert "Escola Exemplo" in page1
    assert "Revisão 7" in page1
    assert "02/01/2027" in page1


# ---------------------------------------------------------------------------
# F6-R49 / F6-D28: ZIP with unique sanitized filenames
# ---------------------------------------------------------------------------


def test_f6_r49_zip_deduplicates_names_and_handles_101_files():
    used: set[str] = set()
    assert safe_pdf_filename("Ana Silva", used) == "Ana Silva.pdf"
    assert safe_pdf_filename("Ana Silva", used) == "Ana Silva (2).pdf"
    assert safe_pdf_filename("10.º A / B: C", used) == "10.º A _ B_ C.pdf"

    items = [(f"Turma {i:02d}", b"%PDF-1.4\nclass") for i in range(1, 37)]
    items += [("Ana Silva", b"%PDF-1.4\nana1"), ("Ana Silva", b"%PDF-1.4\nana2")]
    items += [(f"Professor {i:02d}", b"%PDF-1.4\nteacher") for i in range(3, 66)]
    assert len(items) == 101

    raw_zip = build_pdfs_zip(items)
    raw_zip_2 = build_pdfs_zip(items)
    assert raw_zip == raw_zip_2  # deterministic

    with zipfile.ZipFile(io.BytesIO(raw_zip)) as zf:
        names = zf.namelist()
        assert len(names) == 101
        assert len(set(names)) == 101
        assert "Ana Silva.pdf" in names
        assert "Ana Silva (2).pdf" in names
