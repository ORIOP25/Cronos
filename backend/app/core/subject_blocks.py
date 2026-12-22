"""Block rules of a subject, counted in consecutive lesson periods (W16).

Pure: the API schemas, the subject service and the CSV import share these rules.
"""

MAX_BLOCK_PERIODS = 12
BLOCK_FIELDS = ("block_min", "block_max", "block_day_max")
# What the CSV gives a subject that becomes technological without any block cell.
TECHNOLOGICAL_BLOCK_DEFAULT = {
    "block_min": 2,
    "block_max": 4,
    "block_day_max": 4,
    "block_single_shift": True,
}
BLOCK_ERROR_MESSAGES = {
    "SUBJECT_BLOCK_RANGE": (
        f"Os tempos por bloco e por dia têm de estar entre 1 e {MAX_BLOCK_PERIODS}."
    ),
    "SUBJECT_BLOCK_ORDER": (
        "O mínimo de tempos seguidos não pode passar o máximo, e nenhum dos dois "
        "pode passar o máximo de tempos por dia."
    ),
}


class BlockRuleError(ValueError):
    def __init__(self, code: str) -> None:
        super().__init__(BLOCK_ERROR_MESSAGES[code])
        self.code = code


def block_error_code(
    block_min: int | None, block_max: int | None, block_day_max: int | None
) -> str | None:
    """The broken rule of these limits, or None. An absent limit means no rule."""
    values = (block_min, block_max, block_day_max)
    if any(value is not None and not 1 <= value <= MAX_BLOCK_PERIODS for value in values):
        return "SUBJECT_BLOCK_RANGE"
    present = [value for value in values if value is not None]
    if present != sorted(present):
        return "SUBJECT_BLOCK_ORDER"
    return None
