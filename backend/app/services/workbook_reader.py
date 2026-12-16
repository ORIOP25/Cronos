"""Read an .xlsx file into plain rows, with hard limits and clear errors.

Pure of the database. openpyxl is imported inside the function, so an idle server does not pay
for it. The limits are checked on the zip directory and again while decompressing, so a
directory that lies about the sizes is not trusted.
"""

from __future__ import annotations

import io
import zipfile
from collections.abc import Container

MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024
MAX_ENTRIES = 200
MAX_ROWS = 20_000
MAX_COLUMNS = 50
_OLE_MAGIC = bytes.fromhex("D0CF11E0A1B11AE1")
_CHUNK = 64 * 1024

Rows = tuple[tuple[object, ...], ...]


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
    with archive:
        entries = archive.infolist()
        if len(entries) > MAX_ENTRIES:
            raise WorkbookReadError("too_many_entries", "O ficheiro tem demasiados componentes.")
        if sum(entry.file_size for entry in entries) > MAX_UNCOMPRESSED_BYTES:
            raise WorkbookReadError("expands_too_much", "O ficheiro expande para demasiados dados.")
        _check_real_sizes(archive, entries)


def _check_real_sizes(archive: zipfile.ZipFile, entries: list[zipfile.ZipInfo]) -> None:
    """Decompress in chunks and count: the directory is only a claim."""
    total = 0
    try:
        for entry in entries:
            with archive.open(entry) as stream:
                while chunk := stream.read(_CHUNK):
                    total += len(chunk)
                    if total > MAX_UNCOMPRESSED_BYTES:
                        raise WorkbookReadError(
                            "expands_too_much", "O ficheiro expande para demasiados dados."
                        )
    except (zipfile.BadZipFile, EOFError, OSError, ValueError, zipfile.LargeZipFile) as error:
        raise WorkbookReadError("corrupt", "O ficheiro está corrompido.") from error


def _trim_row(values: tuple[object, ...]) -> tuple[object, ...]:
    end = len(values)
    while end and values[end - 1] in (None, ""):
        end -= 1
    return values[:end]


def _read_sheet(sheet) -> Rows:
    rows: list[tuple[object, ...]] = []
    for index, cells in enumerate(sheet.iter_rows(), start=1):
        if any(getattr(cell, "data_type", None) == "e" for cell in cells):
            raise WorkbookReadError(
                "error_cell", f"A folha {sheet.title!r} tem uma célula com erro na linha {index}."
            )
        values = _trim_row(tuple(getattr(cell, "value", None) for cell in cells))
        if values and index > MAX_ROWS:
            raise WorkbookReadError(
                "too_many_rows", f"A folha {sheet.title!r} excede {MAX_ROWS} linhas."
            )
        if len(values) > MAX_COLUMNS:
            raise WorkbookReadError(
                "too_many_columns", f"A folha {sheet.title!r} excede {MAX_COLUMNS} colunas."
            )
        if index > 2 * MAX_ROWS:
            break
        rows.append(values)
    while rows and not rows[-1]:
        rows.pop()
    return tuple(rows)


def read_workbook(data: bytes, only: Container[str] | None = None) -> dict[str, Rows]:
    """Sheet name -> rows (row ``n`` of the sheet is ``rows[n - 1]``; rows have different lengths)."""
    _check_archive(data)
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
            if only is None or sheet.title in only
        }
    except WorkbookReadError:
        raise
    except Exception as error:
        raise WorkbookReadError("corrupt", "O ficheiro está corrompido.") from error
    finally:
        workbook.close()
