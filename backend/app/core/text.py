"""Small pure text and number-format helpers shared across layers."""

from __future__ import annotations

import unicodedata
from decimal import Decimal


def clean_text(value: object) -> str:
    return " ".join(str(value or "").strip().split())


def has_nul_byte(value: str) -> bool:
    """PostgreSQL text rejects NUL, so such a token can never match a stored link."""
    return "\x00" in value


def fold_text(value: str) -> str:
    """Lowercase and strip accents, so users may type ``Impossível`` or ``impossivel``."""
    return "".join(
        character
        for character in unicodedata.normalize("NFKD", clean_text(value).casefold())
        if not unicodedata.combining(character)
    )


def format_hours(minutes: int) -> str:
    """Minutes as hours the way the school writes them: ``10`` or ``12,5``."""
    hours = Decimal(minutes) / 60
    text = f"{hours:.4f}".rstrip("0").rstrip(".")
    return text.replace(".", ",")
