import io
import struct
import subprocess
import sys
import zipfile

import pytest

from app.services import workbook_reader
from app.services.workbook_reader import WorkbookReadError, read_workbook
from tests._support.school_workbooks import school_plan_sheets, school_plan_workbook, workbook_bytes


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


def test_error_cell_is_refused():
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell

    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet("S")
    bad = WriteOnlyCell(sheet, value="#DIV/0!")
    bad.data_type = "e"
    sheet.append([bad])
    buffer = io.BytesIO()
    workbook.save(buffer)
    assert _error_code(buffer.getvalue()) == "error_cell"


def test_importing_the_reader_does_not_import_openpyxl():
    code = "import sys, app.services.workbook_reader; assert 'openpyxl' not in sys.modules"
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
