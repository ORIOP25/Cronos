"""Pure document export renderers (PDF timetables, ZIP bundles and eSchooling)."""

from __future__ import annotations

from importlib import import_module
from typing import Any

_PDF_EXPORTS = {
    "HolidayEntry",
    "SubjectTeacherEntry",
    "TimetableBlock",
    "TimetableEntity",
    "TimetablePdfRequest",
    "build_pdfs_zip",
    "render_timetables_pdf",
    "safe_pdf_filename",
}

__all__ = [
    "HolidayEntry",
    "SubjectTeacherEntry",
    "TimetableBlock",
    "TimetableEntity",
    "TimetablePdfRequest",
    "build_pdfs_zip",
    "render_timetables_pdf",
    "safe_pdf_filename",
]


def __getattr__(name: str) -> Any:
    if name in _PDF_EXPORTS:
        module = import_module("app.exports.timetable_pdf")
        value = getattr(module, name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
