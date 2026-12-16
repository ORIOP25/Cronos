"""Read an .xlsx file into plain rows, with hard limits and clear errors.

Pure of the database. openpyxl is imported inside the function, so an idle server does not pay
for it. The limits are checked on the zip directory and again while decompressing, so a
directory that lies about the sizes is not trusted.
"""

from __future__ import annotations

import io
import re
import zipfile
import zlib
from collections.abc import Collection
from dataclasses import dataclass

MAX_FILE_BYTES = 5 * 1024 * 1024
# The real plan expands to about 1.7 MB.
MAX_UNCOMPRESSED_BYTES = 12 * 1024 * 1024
MAX_STYLES_BYTES = 1024 * 1024
MAX_CELLS = 400_000
MAX_ENTRIES = 200
MAX_ROWS = 20_000
MAX_COLUMNS = 50
_OLE_MAGIC = bytes.fromhex("D0CF11E0A1B11AE1")
_CHUNK = 64 * 1024
_STYLES = "xl/styles.xml"
_CELL_START = re.compile(rb"<(?:\w+:)?c[\s/>]")
# A cell whose row number has 5 to 7 digits, with its content; the row limit is checked on the number.
_FAR_CELL = re.compile(
    rb'<(?:\w+:)?c\s[^>]*?\br="[A-Za-z]{1,3}(\d{5,7})"[^>]*?(?:/>|>(.*?)</(?:\w+:)?c>)', re.DOTALL
)
_HAS_VALUE = re.compile(rb"<(?:\w+:)?(?:v|t)(?:\s[^>]*)?>[^<]")

Rows = tuple[tuple[object, ...], ...]


@dataclass(frozen=True)
class CellError:
    """An Excel error value (``#N/A``). The policy decides if the plan reads that cell."""

    text: str


def sheet_key(name: str) -> str:
    return re.sub(r"\s+", " ", name.strip()).casefold()


class WorkbookReadError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _check_archive(data: bytes) -> None:
    if len(data) > MAX_FILE_BYTES:
        raise WorkbookReadError("file_too_large", "O ficheiro excede 5 MiB.")
    if data.startswith(_OLE_MAGIC):
        raise WorkbookReadError(
            "encrypted",
            "O ficheiro está protegido por palavra-passe ou não é um .xlsx. Guarde-o sem palavra-passe.",
        )
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as error:
        raise WorkbookReadError("not_xlsx", "O ficheiro não é um .xlsx válido.") from error
    except _ZIP_ERRORS as error:
        raise WorkbookReadError("corrupt", "O ficheiro está corrompido.") from error
    with archive:
        entries = archive.infolist()
        if len(entries) > MAX_ENTRIES:
            raise WorkbookReadError("too_many_entries", "O ficheiro tem demasiados componentes.")
        if sum(entry.file_size for entry in entries) > MAX_UNCOMPRESSED_BYTES:
            raise WorkbookReadError("expands_too_much", "O ficheiro expande para demasiados dados.")
        _check_real_sizes(archive, entries)


_ZIP_ERRORS = (
    zipfile.BadZipFile,
    zipfile.LargeZipFile,
    zlib.error,
    EOFError,
    OSError,
    ValueError,
    RuntimeError,  # encrypted member
    NotImplementedError,  # unsupported compression method
)


def _expands_too_much() -> WorkbookReadError:
    return WorkbookReadError("expands_too_much", "O ficheiro expande para demasiados dados.")


def _read_part(archive: zipfile.ZipFile, entry: zipfile.ZipInfo, budget: int) -> bytes:
    """Decompress in chunks and stop at ``budget``: the directory is only a claim."""
    limit = MAX_STYLES_BYTES if entry.filename == _STYLES else budget
    parts: list[bytes] = []
    size = 0
    with archive.open(entry) as stream:
        while chunk := stream.read(_CHUNK):
            size += len(chunk)
            if size > min(limit, budget):
                raise _expands_too_much()
            parts.append(chunk)
    return b"".join(parts)


def _check_sheet_part(content: bytes) -> None:
    cells = sum(1 for _ in _CELL_START.finditer(content))
    if cells > MAX_CELLS:
        raise WorkbookReadError("too_many_cells", "A folha tem demasiadas células.")
    for match in _FAR_CELL.finditer(content):
        if int(match.group(1)) > MAX_ROWS and _HAS_VALUE.search(match.group(2) or b""):
            raise WorkbookReadError("too_many_rows", f"Uma folha excede {MAX_ROWS} linhas.")


def _check_real_sizes(archive: zipfile.ZipFile, entries: list[zipfile.ZipInfo]) -> None:
    """Read every part once, within the total budget, and check what openpyxl would meet."""
    remaining = MAX_UNCOMPRESSED_BYTES
    try:
        for entry in entries:
            content = _read_part(archive, entry, remaining)
            remaining -= len(content)
            if entry.filename.startswith("xl/worksheets/") and entry.filename.endswith(".xml"):
                _check_sheet_part(content)
    except WorkbookReadError:
        raise
    except _ZIP_ERRORS as error:
        raise WorkbookReadError("corrupt", "O ficheiro está corrompido.") from error


def _trim_row(values: tuple[object, ...]) -> tuple[object, ...]:
    end = len(values)
    while end and values[end - 1] in (None, ""):
        end -= 1
    return values[:end]


def _value(cell) -> object:
    value = getattr(cell, "value", None)
    return CellError(str(value)) if getattr(cell, "data_type", None) == "e" else value


def _read_sheet(sheet) -> Rows:
    rows: list[tuple[object, ...]] = []
    # max_col: the declared dimension is only a claim, a further column must still be seen.
    for index, cells in enumerate(sheet.iter_rows(max_col=MAX_COLUMNS + 1), start=1):
        values = _trim_row(tuple(_value(cell) for cell in cells))
        if values and index > MAX_ROWS:
            raise WorkbookReadError(
                "too_many_rows", f"A folha {sheet.title!r} excede {MAX_ROWS} linhas."
            )
        if len(values) > MAX_COLUMNS:
            raise WorkbookReadError(
                "too_many_columns", f"A folha {sheet.title!r} excede {MAX_COLUMNS} colunas."
            )
        if index > 2 * MAX_ROWS:  # cells further down were already refused on the raw part
            break
        rows.append(values)
    while rows and not rows[-1]:
        rows.pop()
    return tuple(rows)


def read_workbook(data: bytes, only: Collection[str] | None = None) -> dict[str, Rows]:
    """Sheet name -> rows (row ``n`` of the sheet is ``rows[n - 1]``; rows have different lengths)."""
    _check_archive(data)
    wanted = None if only is None else {sheet_key(name) for name in only}
    from openpyxl import load_workbook

    try:
        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as error:
        raise WorkbookReadError(
            "corrupt", "O ficheiro está corrompido ou não é um .xlsx válido."
        ) from error
    try:
        return {
            sheet.title: _read_sheet(sheet)
            for sheet in workbook.worksheets
            if wanted is None or sheet_key(sheet.title) in wanted
        }
    except WorkbookReadError:
        raise
    except Exception as error:
        raise WorkbookReadError("corrupt", "O ficheiro está corrompido.") from error
    finally:
        workbook.close()
