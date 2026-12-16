import io
import struct
import subprocess
import sys
import time
import zipfile
import zlib

import pytest

from app.services import workbook_reader
from app.services.workbook_reader import CellError, WorkbookReadError, read_workbook
from tests._support.school_workbooks import (
    real_scale_sheets,
    school_plan_sheets,
    school_plan_workbook,
    workbook_bytes,
)


def _zip_with(entries: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def _fail_if_parsed(monkeypatch):
    import openpyxl

    def parser_called(*_args, **_kwargs):
        raise AssertionError("the workbook parser must not run")

    monkeypatch.setattr(openpyxl, "load_workbook", parser_called)


def _error_code(data: bytes, **kwargs) -> str:
    with pytest.raises(WorkbookReadError) as caught:
        read_workbook(data, **kwargs)
    return caught.value.code


def test_reads_every_sheet_with_rows_in_order():
    sheets = school_plan_sheets(classes=2)
    read = read_workbook(workbook_bytes(sheets))
    assert list(read) == ["DSD", "Matrizes", "Abreviaturas"]
    assert read["Matrizes"][0][1] == "Ano"
    assert len(read["Matrizes"]) == len(sheets["Matrizes"])
    assert read["Matrizes"][1][6] == sheets["Matrizes"][1][6]


def test_only_the_requested_sheets_are_read():
    read = read_workbook(school_plan_workbook(), only={"DSD"})
    assert list(read) == ["DSD"]


def test_rows_may_have_different_lengths():
    read = read_workbook(workbook_bytes({"S": [["a", "b", "c"], ["x"], [], ["p", "q"]]}))
    assert all(len(row) <= 3 for row in read["S"])
    assert read["S"][1][0] == "x"
    assert read["S"][3][1] == "q"


def test_rows_are_read_without_dimension_tag_and_with_namespace_prefix():
    import re

    source = school_plan_workbook()
    with zipfile.ZipFile(io.BytesIO(source)) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    sheet_name = "xl/worksheets/sheet1.xml"
    xml = entries[sheet_name].decode()
    xml = re.sub(r"<dimension[^>]*/>", "", xml)
    xml = xml.replace(
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"',
        '<x:worksheet xmlns:x="http://schemas.openxmlformats.org/spreadsheetml/2006/main"',
    )
    xml = re.sub(r"<(/?)(?!x:|\?)(\w)", r"<\1x:\2", xml)
    assert "<x:sheetData" in xml and "<dimension" not in xml
    entries[sheet_name] = xml.encode()
    read = read_workbook(_zip_with(entries))
    assert read["DSD"][0][0] == "Número de Processo"
    assert len(read["DSD"]) == 5


def test_not_a_zip_is_refused():
    assert _error_code(b"not a workbook at all") == "not_xlsx"


def test_password_protected_file_is_refused():
    assert _error_code(bytes.fromhex("D0CF11E0A1B11AE1") + b"\0" * 100) == "encrypted"


def test_zip_that_is_not_a_workbook_is_corrupt():
    assert _error_code(_zip_with({"hello.txt": b"hi"})) == "corrupt"


def test_file_over_five_mib_is_refused():
    assert _error_code(b"x" * (workbook_reader.MAX_FILE_BYTES + 1)) == "file_too_large"


def test_f1_r18_a_file_that_expands_to_hundreds_of_mb_is_refused_before_parsing(monkeypatch):
    _fail_if_parsed(monkeypatch)
    bomb = _zip_with({"xl/worksheets/sheet1.xml": b"0" * (300 * 1024 * 1024)})
    assert len(bomb) < workbook_reader.MAX_FILE_BYTES
    assert _error_code(bomb) == "expands_too_much"


def test_directory_that_lies_about_the_size_is_not_trusted(monkeypatch):
    _fail_if_parsed(monkeypatch)
    big = _zip_with({"xl/worksheets/sheet1.xml": b"0" * (60 * 1024 * 1024)})
    lying = bytearray(big)
    for signature, offset in ((b"PK\x03\x04", 22), (b"PK\x01\x02", 24)):
        at = lying.index(signature)
        lying[at + offset : at + offset + 4] = struct.pack("<I", 10)
    assert _error_code(bytes(lying)) in {"expands_too_much", "corrupt"}


def test_too_many_entries_are_refused(monkeypatch):
    _fail_if_parsed(monkeypatch)
    many = _zip_with({f"f{n}.txt": b"a" for n in range(workbook_reader.MAX_ENTRIES + 1)})
    assert _error_code(many) == "too_many_entries"


def test_sheet_with_too_many_rows_is_refused():
    rows = [["x"]] * (workbook_reader.MAX_ROWS + 1)
    assert _error_code(workbook_bytes({"S": rows})) == "too_many_rows"


def test_sheet_with_too_many_columns_is_refused():
    rows = [["x"] * (workbook_reader.MAX_COLUMNS + 1)]
    assert _error_code(workbook_bytes({"S": rows})) == "too_many_columns"


def _error_cell_workbook(title="S") -> bytes:
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell

    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet(title)
    bad = WriteOnlyCell(sheet, value="#N/A")
    bad.data_type = "e"
    sheet.append(["ok", bad])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def test_error_cell_is_returned_as_a_marker_for_the_policy_to_report():
    assert read_workbook(_error_cell_workbook())["S"] == (("ok", CellError("#N/A")),)


def test_only_matches_sheet_names_like_the_policy_does():
    read = read_workbook(_error_cell_workbook(" d s  d"), only={"D S D"})
    assert list(read) == [" d s  d"]


def _patch_headers(data: bytes, local: int, central: int, fmt: str, value: int) -> bytes:
    patched = bytearray(data)
    for signature, offset in ((b"PK\x03\x04", local), (b"PK\x01\x02", central)):
        at = patched.index(signature) + offset
        patched[at : at + struct.calcsize(fmt)] = struct.pack(fmt, value)
    return bytes(patched)


def _stored_zip() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr("xl/worksheets/sheet1.xml", b"hello hello hello")
    return buffer.getvalue()


def _encrypted_flag() -> bytes:
    return _patch_headers(_stored_zip(), 6, 8, "<H", 1)


def _unsupported_method() -> bytes:
    return _patch_headers(_stored_zip(), 8, 10, "<H", 99)


def _broken_deflate() -> bytes:
    return _patch_headers(_stored_zip(), 8, 10, "<H", 8)


@pytest.mark.parametrize("make", [_encrypted_flag, _unsupported_method, _broken_deflate])
def test_zip_members_that_cannot_be_decompressed_are_corrupt(make, monkeypatch):
    _fail_if_parsed(monkeypatch)
    assert _error_code(make()) == "corrupt"


@pytest.mark.parametrize("error", [zlib.error, OSError, ValueError, NotImplementedError])
def test_zip_directory_errors_are_corrupt(error, monkeypatch):
    def broken(*_args, **_kwargs):
        raise error("bad")

    data = _stored_zip()
    monkeypatch.setattr(workbook_reader.zipfile, "ZipFile", broken)
    assert _error_code(data) == "corrupt"


def test_styles_part_over_one_mib_is_refused(monkeypatch):
    _fail_if_parsed(monkeypatch)
    big = _zip_with({"xl/styles.xml": b"0" * (1024 * 1024 + 1)})
    assert _error_code(big) == "expands_too_much"


def test_archive_over_twelve_mib_is_refused(monkeypatch):
    _fail_if_parsed(monkeypatch)
    big = _zip_with({"xl/worksheets/sheet1.xml": b" " * (13 * 1024 * 1024)})
    assert _error_code(big) == "expands_too_much"


def test_sheet_with_too_many_cell_elements_is_refused_before_parsing(monkeypatch):
    _fail_if_parsed(monkeypatch)
    monkeypatch.setattr(workbook_reader, "MAX_CELLS", 50)
    assert _error_code(workbook_bytes({"S": [["x"] * 10] * 6})) == "too_many_cells"
    prefixed = _zip_with({"xl/worksheets/sheet1.xml": b"<x:c r='A1'/>" * 51})
    assert _error_code(prefixed) == "too_many_cells"
    assert _error_code(_zip_with({"xl/worksheets/s.xml": b"<c>" * 51})) == "too_many_cells"


def test_a_real_size_plan_is_far_below_the_limits():
    data = workbook_bytes(real_scale_sheets())
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        total = sum(entry.file_size for entry in archive.infolist())
    assert total < workbook_reader.MAX_UNCOMPRESSED_BYTES / 4
    assert len(read_workbook(data)["Matrizes"]) > 1000


def _edit_sheet(data: bytes, edit) -> bytes:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    entries["xl/worksheets/sheet1.xml"] = edit(
        entries["xl/worksheets/sheet1.xml"].decode()
    ).encode()
    return _zip_with(entries)


def test_a_column_beyond_the_limit_is_found_although_the_dimension_says_otherwise():
    import re

    def narrow(xml: str) -> str:
        xml = re.sub(r"<dimension[^>]*/>", "", xml)
        return xml.replace("<sheetData", '<dimension ref="A1:A1"/><sheetData', 1)

    wide = workbook_bytes({"S": [["x"] * (workbook_reader.MAX_COLUMNS + 1)]})
    assert _error_code(_edit_sheet(wide, narrow)) == "too_many_columns"


def _with_far_row(cell: str) -> bytes:
    far = f'<row r="1048576">{cell}</row></sheetData>'
    return _edit_sheet(workbook_bytes({"S": [["a"]]}), lambda xml: xml.replace("</sheetData>", far))


def test_a_filled_cell_far_below_the_row_limit_is_refused_quickly():
    started = time.perf_counter()
    code = _error_code(_with_far_row('<c r="A1048576" t="inlineStr"><is><t>x</t></is></c>'))
    assert code == "too_many_rows"
    assert time.perf_counter() - started < 2


def test_an_empty_formatted_cell_far_below_the_row_limit_is_ignored_quickly():
    started = time.perf_counter()
    assert read_workbook(_with_far_row('<c r="A1048576" s="1"/>'))["S"] == (("a",),)
    assert time.perf_counter() - started < 2


def test_duplicate_zip_entries_do_not_crash():
    import warnings

    with zipfile.ZipFile(io.BytesIO(school_plan_workbook())) as source:
        names = source.namelist()
        entries = [(name, source.read(name)) for name in names]
    buffer = io.BytesIO()
    with warnings.catch_warnings(), zipfile.ZipFile(buffer, "w") as archive:
        warnings.simplefilter("ignore")
        for name, content in [*entries, entries[-1]]:
            archive.writestr(name, content)
    try:
        read_workbook(buffer.getvalue())
    except WorkbookReadError:
        pass  # a clear refusal is fine; an unhandled error is not


def test_a_chart_sheet_named_like_a_plan_sheet_does_not_crash():
    from openpyxl import Workbook

    workbook = Workbook()
    workbook.active.title = "Other"
    workbook.create_chartsheet("DSD")
    buffer = io.BytesIO()
    workbook.save(buffer)
    try:
        read_workbook(buffer.getvalue(), only={"DSD"})
    except WorkbookReadError:
        pass


def test_importing_the_reader_does_not_import_openpyxl():
    code = "import sys, app.services.workbook_reader; assert 'openpyxl' not in sys.modules"
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
