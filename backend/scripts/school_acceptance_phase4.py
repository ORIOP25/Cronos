"""Phase 4 local school acceptance: pure reading and checking (S26a).

Reads the school's rules from its configuration, says them in neutral facts,
builds the API bodies and checks a timetable without importing ``app``.
"""

from __future__ import annotations

import unicodedata
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from itertools import combinations
from typing import Any


@dataclass(frozen=True)
class Lesson:
    key: str
    assignment_id: int
    classes: tuple[str, ...]
    teacher: str
    subject: str
    room: str
    building: str | None
    day: date
    start: int
    end: int
    modules: frozenset[str] = frozenset()


@dataclass(frozen=True)
class RuleFact:
    id: Any
    kind: str
    active: bool
    confirmed: bool = True
    start: date | None = None
    end: date | None = None
    dates: tuple[date, ...] = ()
    weekdays: tuple[int, ...] = ()
    start_min: int = 0
    end_min: int = 1440
    teachers: tuple[str, ...] = ()
    classes: tuple[str, ...] = ()
    except_classes: tuple[str, ...] = ()
    courses: tuple[str, ...] = ()
    subjects: tuple[str, ...] = ()
    rooms: tuple[str, ...] = ()
    building: str | None = None
    technological_only: bool = False
    values: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SchoolChoices:
    shift_days: int = 0
    lunch_turns: Mapping[str, tuple[tuple[int, int], ...]] = field(default_factory=dict)
    lunch_window: tuple[int, int] = (750, 870)
    lunch_minutes: int = 60
    concentrated_subjects: tuple[str, ...] = ()
    max_day_minutes: int = 420
    max_week_minutes: int = 2100

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any] | None) -> SchoolChoices:
        data = data or {}
        turns = {
            str(name): tuple((int(start), int(end)) for start, end in rows)
            for name, rows in (data.get("lunch_turns") or {}).items()
        }
        window = data.get("lunch_window", (750, 870))
        return cls(
            shift_days=int(data.get("shift_days", 0) or 0),
            lunch_turns=turns,
            lunch_window=(int(window[0]), int(window[1])),
            lunch_minutes=int(data.get("lunch_minutes", 60)),
            concentrated_subjects=_texts(data.get("concentrated_subjects")),
            max_day_minutes=int(data.get("max_day_minutes", 420)),
            max_week_minutes=int(data.get("max_week_minutes", 2100)),
        )


@dataclass(frozen=True)
class SchoolRules:
    facts: tuple[RuleFact, ...]
    settings: tuple[tuple[Any, str | None], ...]


@dataclass(frozen=True)
class CheckContext:
    technological_subjects: frozenset[str] | tuple[str, ...] = ()
    room_computers: Mapping[str, int] = field(default_factory=dict)
    computer_subjects: frozenset[str] | tuple[str, ...] = ()
    course_of_class: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class GroupFact:
    id: Any
    teacher: str
    room: str
    subject: str
    week_minutes: int
    members: tuple[tuple[str, bool], ...]


@dataclass(frozen=True)
class GroupHour:
    group_id: Any
    teacher: str
    room: str
    day: date
    start: int
    end: int


_WEEKDAY_PREFIXES = (
    ("segunda", 0),
    ("terca", 1),
    ("quarta", 2),
    ("quinta", 3),
    ("sexta", 4),
    ("sabado", 5),
    ("domingo", 6),
)


def fold_text(value: Any) -> str:
    """Text matching ignores case, accents and surrounding blanks."""
    text = unicodedata.normalize("NFKD", str(value if value is not None else "").casefold())
    return "".join(ch for ch in text if not unicodedata.combining(ch)).strip()


def _text(value: Any) -> str | None:
    return None if value is None else str(value).strip() or None


def _texts(value: Any) -> tuple[str, ...]:
    items = value if isinstance(value, (list, tuple, set, frozenset)) else (value,)
    out: list[str] = []
    for item in items:
        text = _text(item)
        if text is not None and fold_text(text) not in {fold_text(name) for name in out}:
            out.append(text)
    return tuple(out)


def _names(*values: Any) -> tuple[str, ...]:
    """Every name once: the sheet may repeat one in the singular and the plural column."""
    return tuple(dict.fromkeys(name for value in values for name in _texts(value)))


def _flag(value: Any) -> bool:
    if isinstance(value, str):
        return fold_text(value) in {"true", "1", "sim", "yes", "verdadeiro"}
    return bool(value) if isinstance(value, (bool, int)) else False


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value) if float(value).is_integer() else None
    try:
        number = float(str(value).strip().replace(",", "."))
    except ValueError:
        return None
    return int(number) if number.is_integer() else None


def _to_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip() if value is not None else ""
    try:
        return date.fromisoformat(text[:10]) if text else None
    except ValueError:
        return None


def _dates(value: Any) -> tuple[date, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        parts: list[Any] = [part for part in value.replace(";", ",").split(",") if part.strip()]
    else:
        parts = list(value) if isinstance(value, (list, tuple, set, frozenset)) else [value]
    out: list[date] = []
    for part in parts:
        parsed = _to_date(part)
        if parsed is not None and parsed not in out:
            out.append(parsed)
    return tuple(out)


def _minutes_of(value: Any) -> int:
    return value.hour * 60 + value.minute


def _weekday_index(value: Any) -> int | None:
    number = _int_or_none(value)
    if number is not None:
        return number if 0 <= number <= 6 else None
    folded = fold_text(value)
    for prefix, index in _WEEKDAY_PREFIXES:
        if folded.startswith(prefix):
            return index
    return None


def _weekdays(value: Any) -> tuple[int, ...]:
    if value is None:
        return ()
    items = (
        value.replace(";", ",").split(",")
        if isinstance(value, str)
        else (value if isinstance(value, (list, tuple, set, frozenset)) else (value,))
    )
    out: list[int] = []
    for item in items:
        index = _weekday_index(item)
        if index is not None and index not in out:
            out.append(index)
    return tuple(out)


# --- Reading the school's rules ---


def _time_bounds(row: Mapping[str, Any]) -> tuple[int, int]:
    start = _int_or_none(row.get("hora início"))
    end = _int_or_none(row.get("hora fim"))
    start_min = 0 if start is None else max(0, min(start, 1440))
    end_min = 1440 if end is None else max(0, min(end, 1440))
    if start_min == 0 and end_min in (1439, 1440):
        end_min = 1440
    return start_min, end_min


def _shifted_dates(
    row: Mapping[str, Any], choices: SchoolChoices, shift_before: date | None
) -> tuple[date | None, date | None, tuple[date, ...]]:
    start = _to_date(row.get("início"))
    end = _to_date(row.get("fim"))
    dates = _dates(row.get("datas"))
    periodo = row.get("periodo")
    temporary = bool(periodo) and fold_text(periodo) != "permanente"
    if temporary and choices.shift_days and shift_before is not None:
        anchor = start or (dates[0] if dates else end)
        if anchor is not None and anchor < shift_before:
            delta = timedelta(days=choices.shift_days)
            start = start + delta if start else None
            end = end + delta if end else None
            dates = tuple(day + delta for day in dates)
    return start, end, dates


class _FactList:
    def __init__(self) -> None:
        self.facts: list[RuleFact] = []
        self._used: set[Any] = set()

    def add(self, rule_id: Any, **fields: Any) -> RuleFact:
        fact_id = rule_id
        if fact_id in self._used:
            base = f"{rule_id}:{fields.get('kind', 'fact')}"
            fact_id, suffix = base, 2
            while fact_id in self._used:
                fact_id, suffix = f"{base}{suffix}", suffix + 1
        self._used.add(fact_id)
        fact = RuleFact(id=fact_id, **fields)
        self.facts.append(fact)
        return fact


def _add(
    facts: _FactList,
    rule_id: Any,
    common: Mapping[str, Any],
    kind: str,
    values: Mapping[str, Any] | None = None,
    **extra: Any,
) -> RuleFact:
    return facts.add(rule_id, **{**common, "kind": kind, "values": dict(values or {}), **extra})


def _common_fields(
    row: Mapping[str, Any], choices: SchoolChoices, shift_before: date | None
) -> dict[str, Any]:
    repeat = fold_text(row.get("repetição") or "todas")
    if repeat != "todas":
        raise ValueError(f"Unsupported repetition {repeat!r} in school rule {row.get('id')!r}")
    start, end, dates = _shifted_dates(row, choices, shift_before)
    start_min, end_min = _time_bounds(row)
    return {
        "active": _flag(row.get("ativa", True)),
        "confirmed": True,
        "start": start,
        "end": end,
        "dates": dates,
        "weekdays": _weekdays(row.get("dias da semana")),
        "start_min": start_min,
        "end_min": end_min,
        "teachers": _names(row.get("docentes"), row.get("docente")),
        "classes": _texts(row.get("turmas")),
        "except_classes": _texts(row.get("exceto turmas")),
        "subjects": _names(row.get("disciplinas"), row.get("disciplina")),
    }


def _setting(rule_id, row, common, grids, facts) -> list:
    return [(rule_id, row.get("tipo"))]


def _h_tempos(kind: str, key: str, **extra: Any) -> Callable[..., list]:
    def handler(rule_id, row, common, grids, facts):
        value = _int_or_none(row.get("tempos")) or 0
        _add(facts, rule_id, common, kind, values={key: value, **extra})
        return []

    return handler


def _h_unavailable(rule_id, row, common, grids, facts):
    _add(facts, rule_id, common, "unavailable", building=_text(row.get("local bloqueio")))
    return []


def _h_swap(rule_id, row, common, grids, facts):
    base = dict(common)
    base.update(dates=(), weekdays=(), classes=(), except_classes=(), subjects=())
    base.update(start=None, end=None, start_min=0, end_min=1440)
    values = {
        "from_date": _to_date(row.get("data origem")),
        "to_date": _to_date(row.get("data destino")),
    }
    _add(facts, rule_id, base, "swap", values=values, building=_text(row.get("local destino")))
    return []


def _h_discipline(rule_id, row, common, grids, facts):
    module = _text(row.get("módulo"))
    if module is None:
        _add(facts, rule_id, common, "no_lessons")
    else:
        _add(facts, rule_id, common, "hold", values={"module": module})
    return []


def _h_carga(rule_id, row, common, grids, facts):
    if not common["teachers"]:
        return [(rule_id, row.get("tipo"))]
    mode = fold_text(row.get("modo"))
    tempos, maximo = _int_or_none(row.get("tempos")), _int_or_none(row.get("tempos máximo"))
    if mode.startswith("exat"):
        low = high = tempos
    elif mode.startswith("interval"):
        low, high = tempos, maximo
    elif mode.startswith("min"):
        low, high = tempos, None
    elif mode.startswith("max"):
        low, high = None, tempos
    else:
        raise ValueError(f"Unknown carga mode {row.get('modo')!r} in school rule {rule_id!r}")
    values: dict[str, Any] = {"proportional": _flag(row.get("proporcional"))}
    if low is not None:
        values["low"] = low * 60
    if high is not None:
        values["high"] = high * 60
    _add(facts, rule_id, common, "hours", values=values)
    if _flag(row.get("um dia")):
        _add(facts, rule_id, common, "days", values={"max_days": 1})
    return []


def _h_cargo(rule_id, row, common, grids, facts):
    if not common["teachers"]:
        return [(rule_id, row.get("tipo"))]
    percent = (
        100 if fold_text(row.get("modo")).startswith("reduz") else _int_or_none(row.get("tempos"))
    )
    _add(facts, rule_id, common, "margin", values={"percent": percent or 0})
    return []


def _h_flexibility(rule_id, row, common, grids, facts):
    if _flag(row.get("blocos de dois")):
        _add(facts, rule_id, common, "block", values={"minimum": 2})
    other_rooms, without_computers = (
        _flag(row.get("salas alternativas")),
        _flag(row.get("sem computadores")),
    )
    if other_rooms or without_computers:
        _add(
            facts,
            rule_id,
            common,
            "exception",
            values={"other_rooms": other_rooms, "without_computers": without_computers},
        )
    return []


def _h_required(rule_id, row, common, grids, facts):
    rooms = _texts(row.get("sala")) + _texts(row.get("salas"))
    _add(facts, rule_id, common, "required", rooms=rooms)
    return []


def _h_priority(rule_id, row, common, grids, facts):
    _add(facts, rule_id, common, "priority")
    return []


def _sport_windows(raw, building, grids, rule_id) -> tuple[tuple[int, int, int, int], ...]:
    if not isinstance(raw, Mapping) or building is None:
        return ()
    grid = grids.get(fold_text(building))
    if not grid:
        raise ValueError(f"Unknown building {building!r} in school rule {rule_id!r}")
    out: list[tuple[int, int, int, int]] = []
    for weekday_text, indexes in raw.items():
        weekday = _weekday_index(weekday_text)
        if weekday is None:
            raise ValueError(f"Unknown weekday {weekday_text!r} in school rule {rule_id!r}")
        positions: list[int] = []
        for value in indexes or ():
            index = _int_or_none(value)
            if index is None or not 1 <= index <= len(grid):
                raise ValueError(f"Unknown grid period {value!r} in school rule {rule_id!r}")
            positions.append(index - 1)
        if positions:
            if max(positions) - min(positions) + 1 != len(set(positions)):
                raise ValueError(f"Hours with a gap in school rule {rule_id!r}")
            start = _minutes_of(grid[min(positions)].start)
            end = _minutes_of(grid[max(positions)].end)
            out.append((weekday, start, end, len(positions)))
    return tuple(out)


def _h_sport(rule_id, row, common, grids, facts):
    building = _text(row.get("local"))
    windows = _sport_windows(row.get("janelas semanais"), building, grids, rule_id)
    if not windows:
        return []
    if not _flag(row.get("atividade exterior")):
        hours = tuple((weekday, start, end) for weekday, start, end, _ in windows)
        base = {**common, "teachers": (), "building": building}
        _add(facts, rule_id, base, "window", values={"hours": hours})
        return []
    for weekday, start, end, asked in windows:
        base = {
            **common,
            "building": building,
            "weekdays": (weekday,),
            "start_min": start,
            "end_min": end,
        }
        _add(facts, rule_id, base, "fixed", values={"outside": True, "asked": asked})
    return []


_RULE_HANDLERS: dict[str, Callable[..., list]] = {
    "bloqueio": _h_unavailable,
    "troca_disponibilidade": _h_swap,
    "disciplina": _h_discipline,
    "carga": _h_carga,
    "dias_letivos": _h_tempos("days", "max_days"),
    "cargo": _h_cargo,
    "tecnologia": _h_tempos("block", "maximum", both_shifts=True),
    "flexibilidade": _h_flexibility,
    "desporto": _h_sport,
    "janela": _h_tempos("fixed", "asked", outside=False),
    "simultaneidade": _h_tempos("limit", "maximum"),
    "sala_obrigatoria": _h_required,
    "equilibrio": _h_tempos("balance", "maximum_hours"),
    "prioridade": _h_priority,
    "reuniao": _setting,
    "turma_seguida": _setting,
    "uma_disciplina_dia": _setting,
    "continuidade": _setting,
    "turno": _setting,
    "concentracao": _setting,
}


def _nature_rank(nature: str) -> int:
    if "principal" in nature:
        return 0
    if "secund" in nature or "altern" in nature:
        return 1
    return 2 if "nao prior" in nature else 3


def _convert_room_rule(row, facts: _FactList, ranks: dict[Any, int]) -> list:
    rule_id = row.get("id")
    force, nature = fold_text(row.get("Força")), fold_text(row.get("Natureza"))
    teachers, classes = _texts(row.get("docentes")), _texts(row.get("turmas"))
    courses = _texts(row.get("cursos"))
    subjects = _names(row.get("disciplinas"), row.get("disciplina"))
    rooms = _texts(row.get("Sala(s)")) + _texts(row.get("salas"))
    if not rooms or not (teachers or classes or subjects or courses):
        return [(rule_id, None)]
    if "proibida" in force:
        kind = "forbidden"
    elif "exclusiv" in nature or "reservada" in nature:
        kind = "reserved"
    elif force.startswith("obrigat"):
        kind = "required"
    else:
        kind = "preferred"
    common = {
        "active": True,
        "confirmed": fold_text(row.get("estado")) == "confirmado",
        "start": _to_date(row.get("Válida desde")),
        "teachers": teachers,
        "classes": classes,
        "except_classes": _texts(row.get("exceto turmas")),
        "courses": courses,
        "subjects": subjects,
        "rooms": rooms,
        "technological_only": fold_text(row.get("componente")) == "tecnologica",
    }
    fact = _add(facts, rule_id, common, kind)
    if kind == "preferred":
        ranks[fact.id] = _nature_rank(nature)
    return []


def read_school_rules(
    cfg: Mapping[str, Any],
    choices: SchoolChoices,
    grids: Mapping[str, Sequence[Any]],
    shift_before: date | None,
) -> SchoolRules:
    """Read both school rule sources into neutral facts, plus non-rule settings."""
    facts = _FactList()
    settings: list[tuple[Any, str | None]] = []
    ranks: dict[Any, int] = {}
    for row in cfg.get("regras_configuraveis") or ():
        if not isinstance(row, Mapping):
            continue
        rule_id, tipo = row.get("id"), fold_text(row.get("tipo"))
        handler = _RULE_HANDLERS.get(tipo)
        if handler is None:
            raise ValueError(f"Unknown school rule type {row.get('tipo')!r} in rule {rule_id!r}")
        settings.extend(
            handler(rule_id, row, _common_fields(row, choices, shift_before), grids, facts)
        )
    room_rows = (cfg.get("folhas_operacionais") or {}).get("02_REGRAS_SALAS") or ()
    for row in room_rows:
        if isinstance(row, Mapping):
            settings.extend(_convert_room_rule(row, facts, ranks))
    if ranks:
        indices = [i for i, fact in enumerate(facts.facts) if fact.id in ranks]
        ordered = sorted((facts.facts[i] for i in indices), key=lambda fact: ranks[fact.id])
        for index, fact in zip(indices, ordered, strict=True):
            facts.facts[index] = fact
    return SchoolRules(facts=tuple(facts.facts), settings=tuple(settings))


# --- API bodies ---

_ROOM_TARGETS = frozenset({"teacher", "class", "except_class", "course", "subject", "room"})
_ROOM_KINDS = frozenset({"required", "preferred", "reserved", "forbidden"})
_PREFERENCE_KINDS = frozenset({"preferred", "balance", "priority"})
_TARGET_KINDS: dict[str, frozenset[str]] = {
    "unavailable": frozenset({"teacher", "class", "except_class", "building"}),
    "swap": frozenset({"teacher", "building"}),
    "no_lessons": frozenset({"teacher", "class", "except_class", "subject", "building"}),
    "hold": frozenset({"teacher", "class", "except_class", "subject", "module", "building"}),
    "window": frozenset({"class", "except_class", "subject", "building"}),
    "limit": frozenset({"subject"}),
    "margin": frozenset({"teacher"}),
    "hours": frozenset({"teacher", "class"}),
    "days": frozenset({"teacher", "class"}),
    "block": frozenset({"teacher", "class", "subject"}),
    "required": _ROOM_TARGETS,
    "reserved": _ROOM_TARGETS,
    "forbidden": _ROOM_TARGETS,
    "preferred": _ROOM_TARGETS,
    "exception": frozenset({"teacher", "class", "except_class", "subject"}),
    "fixed": frozenset({"teacher", "class", "subject", "building"}),
    "balance": frozenset({"teacher", "class"}),
    "priority": frozenset({"teacher", "class"}),
}
_BODY_KINDS = {
    "unavailable": "UNAVAILABLE",
    "swap": "SWAP_DAY",
    "no_lessons": "NO_LESSONS",
    "hold": "NO_LESSONS",
    "hours": "TEACHER_HOURS",
    "days": "TEACHER_DAYS",
    "margin": "ROLE_MARGIN",
    "block": "BLOCK_EXCEPTION",
    "window": "SUBJECT_WINDOW",
    "limit": "MAX_SIMULTANEOUS",
    "required": "ROOM_REQUIRED",
    "reserved": "ROOM_RESERVED",
    "forbidden": "ROOM_FORBIDDEN",
    "preferred": "ROOM_PREFERRED",
    "exception": "ROOM_EXCEPTION",
    "fixed": "FIXED_LESSON",
    "balance": "BALANCE_CLASSES",
    "priority": "PRIORITY_CLASSES",
}


def _iso(value: Any) -> Any:
    return value.isoformat() if isinstance(value, date) else value


def _clock(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}:00"


def _params_swap(fact: RuleFact, find) -> dict[str, Any]:
    return {
        "from_date": _iso(fact.values.get("from_date")),
        "to_date": _iso(fact.values.get("to_date")),
    }


def _params_hours(fact: RuleFact, find) -> dict[str, Any]:
    values = fact.values
    params: dict[str, Any] = {"proportional": bool(values.get("proportional", False))}
    if values.get("low") is not None:
        params["min_minutes"] = values["low"]
    if values.get("high") is not None:
        params["max_minutes"] = values["high"]
    return params


def _params_block(fact: RuleFact, find) -> dict[str, Any]:
    values = fact.values
    if "maximum" in values:
        maximum = values["maximum"]
        return {"block_max": maximum, "block_day_max": maximum, "block_single_shift": False}
    return {"block_min": values.get("minimum", 2)}


def _params_preferred(fact: RuleFact, find) -> dict[str, Any]:
    return {"room_order": [find("room", room) for room in fact.rooms]}


def _params_exception(fact: RuleFact, find) -> dict[str, Any]:
    return {key: True for key in ("other_rooms", "without_computers") if fact.values.get(key)}


def _params_fixed(fact: RuleFact, find) -> dict[str, Any]:
    return {} if fact.values.get("outside") else {"lessons": fact.values.get("asked")}


_PARAMS: dict[str, Callable[[RuleFact, Any], dict[str, Any]]] = {
    "swap": _params_swap,
    "hours": _params_hours,
    "days": lambda fact, find: {"max_days": fact.values.get("max_days")},
    "margin": lambda fact, find: {"margin_percent": fact.values.get("percent")},
    "block": _params_block,
    "limit": lambda fact, find: {"max_teachers": fact.values.get("maximum")},
    "preferred": _params_preferred,
    "exception": _params_exception,
    "fixed": _params_fixed,
    "balance": lambda fact, find: {
        "max_difference_minutes": 60 * (fact.values.get("maximum_hours") or 0)
    },
}


def _targets(fact: RuleFact, find, *, include_building: bool = True) -> list[dict[str, Any]]:
    allowed = _TARGET_KINDS.get(fact.kind, frozenset())
    targets: list[dict[str, Any]] = []
    for key, target_kind, role, names in (
        ("teacher", "teacher", "INCLUDE", fact.teachers),
        ("class", "class", "INCLUDE", fact.classes),
        ("except_class", "class", "EXCEPT", fact.except_classes),
        ("course", "course", "INCLUDE", fact.courses),
        ("subject", "subject", "INCLUDE", fact.subjects),
        ("room", "room", "INCLUDE", fact.rooms),
    ):
        if key in allowed:
            targets.extend(
                {"kind": target_kind, "id": find(target_kind, name), "role": role} for name in names
            )
    if "module" in allowed:
        subject = fact.subjects[0] if fact.subjects else ""
        targets.append(
            {
                "kind": "module",
                "id": find("module", (subject, fact.values.get("module"))),
                "role": "INCLUDE",
            }
        )
    if include_building and "building" in allowed and fact.building is not None:
        targets.append(
            {"kind": "building", "id": find("building", fact.building), "role": "INCLUDE"}
        )
    return targets


def _status(fact: RuleFact) -> str:
    return "OFF" if not fact.active else "TO_CONFIRM" if not fact.confirmed else "ACTIVE"


def _add_dates(body: dict[str, Any], fact: RuleFact) -> None:
    if fact.start is not None:
        body["starts_on"] = fact.start.isoformat()
    if fact.end is not None:
        body["ends_on"] = fact.end.isoformat()


def _add_times(body: dict[str, Any], start_min: int, end_min: int) -> None:
    if start_min != 0 or end_min < 1440:
        body["start_time"] = _clock(start_min)
        body["end_time"] = _clock(min(end_min, 1439))


def rule_bodies(fact: RuleFact, find) -> list[dict[str, Any]]:
    """Build the ``school-rules`` API bodies for one fact; ``find(kind, name)`` gives ids."""
    kind = _BODY_KINDS.get(fact.kind)
    if kind is None:
        raise ValueError(f"Unknown rule fact kind {fact.kind!r}")
    strength = "PREFERENCE" if fact.kind in _PREFERENCE_KINDS else "HARD"
    if fact.kind == "window":
        if fact.dates:
            raise ValueError(f"A window cannot have single dates: {fact.id!r}")
        targets = _targets(fact, find)
        bodies: list[dict[str, Any]] = []
        for weekday, start, end in fact.values.get("hours", ()):
            body = {
                "kind": kind,
                "strength": strength,
                "status": _status(fact),
                "params": {},
                "targets": list(targets),
                "weekdays": [weekday],
            }
            _add_dates(body, fact)
            _add_times(body, start, end)
            bodies.append(body)
        return bodies
    params_fn = _PARAMS.get(fact.kind)
    params = dict(params_fn(fact, find) if params_fn else {})
    if fact.kind in _ROOM_KINDS and fact.technological_only:
        params["technological_only"] = True
    include_building = fact.kind != "fixed" or bool(fact.values.get("outside"))
    body = {
        "kind": kind,
        "strength": strength,
        "status": _status(fact),
        "params": params,
        "targets": _targets(fact, find, include_building=include_building),
    }
    if fact.kind != "swap":
        if fact.dates:
            body["dates"] = [day.isoformat() for day in fact.dates]
        else:
            _add_dates(body, fact)
            if fact.weekdays:
                body["weekdays"] = list(fact.weekdays)
        _add_times(body, fact.start_min, fact.end_min)
    return [body]


# --- Checks: shared helpers ---


def _fold_context(context: CheckContext | None) -> tuple:
    context = context or CheckContext()
    return (
        frozenset(fold_text(s) for s in context.technological_subjects),
        frozenset(fold_text(s) for s in context.computer_subjects),
        {fold_text(room): n for room, n in context.room_computers.items()},
        {fold_text(cls): fold_text(course) for cls, course in context.course_of_class.items()},
    )


def _audience(fact: RuleFact) -> tuple:
    return (
        frozenset(fold_text(value) for value in fact.teachers),
        frozenset(fold_text(value) for value in fact.classes),
        frozenset(fold_text(value) for value in fact.except_classes),
        frozenset(fold_text(value) for value in fact.courses),
        frozenset(fold_text(value) for value in fact.subjects),
        fold_text(fact.building) if fact.building is not None else None,
        fact.technological_only,
    )


def _aud_matches(aud, teacher, classes, subject, ctx, need_subject=False) -> bool:
    teachers, included, excepted, courses, subjects, _, tech_only = aud
    tech, _, _, course_of = ctx
    if teachers and fold_text(teacher) not in teachers:
        return False
    if included or excepted:
        if not any(
            (not included or fold_text(name) in included) and fold_text(name) not in excepted
            for name in classes
        ):
            return False
    if (need_subject or subjects) and fold_text(subject) not in subjects:
        return False
    if courses:
        missing = next((name for name in classes if fold_text(name) not in course_of), None)
        if missing is not None:
            raise ValueError(f"Class {missing!r} has no course in context")
        if not any(course_of[fold_text(name)] in courses for name in classes):
            return False
    if tech_only:
        if not tech:
            raise ValueError("Technological-only rule needs technological_subjects in context")
        return fold_text(subject) in tech
    return True


def _reaches(aud, lesson: Lesson, ctx, *, need_subject=False) -> bool:
    if aud[5] is not None and fold_text(lesson.building or "") != aud[5]:
        return False
    return _aud_matches(aud, lesson.teacher, lesson.classes, lesson.subject, ctx, need_subject)


def _in_force(fact: RuleFact, day: date) -> bool:
    return (
        fact.active
        and fact.confirmed
        and (fact.start is None or day >= fact.start)
        and (fact.end is None or day <= fact.end)
        and (not fact.dates or day in fact.dates)
        and (not fact.weekdays or day.weekday() in fact.weekdays)
    )


def _overlaps_closed(fact: RuleFact, lesson: Lesson) -> bool:
    return lesson.start < fact.end_min and fact.start_min < lesson.end


def _lesson_label(lesson: Lesson) -> str:
    return (
        f"{lesson.key} {lesson.day.isoformat()} {lesson.teacher} "
        f"{','.join(lesson.classes)} {lesson.subject} {lesson.room}"
    )


def _result(kind: str, reached: int, violations: int, samples: list[str], **extra: Any) -> dict:
    return {
        "kind": kind,
        "reached": reached,
        "violations": violations,
        "samples": samples[:5],
        **extra,
    }


def _scoped(
    fact: RuleFact,
    lessons: Sequence[Lesson],
    ctx,
    *,
    need_subject: bool = False,
    require_teacher: bool = False,
) -> list[Lesson]:
    aud = _audience(fact)
    if require_teacher and not aud[0]:
        return []
    if need_subject and not fact.subjects:
        raise ValueError(f"Rule {fact.id!r} needs a subject but has none")
    return [
        lesson
        for lesson in lessons
        if _in_force(fact, lesson.day) and _reaches(aud, lesson, ctx, need_subject=need_subject)
    ]


def _iso_week(day: date) -> tuple[int, int]:
    iso = day.isocalendar()
    return iso[0], iso[1]


def _proportional_share(minutes: int, days: int, week_days: int) -> int:
    return ((2 * (minutes // 60) * days + week_days) // (2 * week_days)) * 60


def _peak_overlap(rows: Sequence[Lesson]) -> int:
    events = sorted(
        [(lesson.start, 1) for lesson in rows] + [(lesson.end, -1) for lesson in rows],
        key=lambda event: (event[0], event[1]),
    )
    current = peak = 0
    for _, delta in events:
        current += delta
        peak = max(peak, current)
    return peak


def _check_closed(fact: RuleFact, lessons, facts, ctx) -> dict:
    reached = _scoped(fact, lessons, ctx, need_subject=fact.kind in {"no_lessons", "hold"})
    bad = [lesson for lesson in reached if _overlaps_closed(fact, lesson)]
    return _result(fact.kind, len(reached), len(bad), [_lesson_label(item) for item in bad])


def _check_hold(fact: RuleFact, lessons, facts, ctx) -> dict:
    module = fold_text(fact.values.get("module", ""))
    reached = _scoped(fact, lessons, ctx, need_subject=True)
    bad = [
        lesson
        for lesson in reached
        if module in {fold_text(item) for item in lesson.modules} and _overlaps_closed(fact, lesson)
    ]
    return _result("hold", len(reached), len(bad), [_lesson_label(item) for item in bad])


def _check_swap(fact: RuleFact, lessons, facts, ctx) -> dict:
    from_date = _to_date(fact.values.get("from_date"))
    if from_date is None:
        raise ValueError(f"Swap rule {fact.id!r} has no origin date")
    if not _in_force(fact, from_date):
        return _result("swap", 0, 0, [])
    # The teacher leaves the first day in every building; the building is the second day's.
    aud = _audience(replace(fact, building=None))
    rows = [lesson for lesson in lessons if lesson.day == from_date and _reaches(aud, lesson, ctx)]
    return _result("swap", len(rows), len(rows), [_lesson_label(item) for item in rows])


def _check_window(fact: RuleFact, lessons, facts, ctx) -> dict:
    """Windows of one lesson add up, and an activity outside the school opens its own hours."""
    windows = [(row, _audience(row)) for row in facts if row.kind == "window"]
    outside = [
        (row, _audience(replace(row, building=None)))
        for row in facts
        if row.kind == "fixed" and row.values.get("outside")
    ]

    def is_open(lesson: Lesson) -> bool:
        return any(
            lesson.day.weekday() == int(day) and lesson.start >= start and lesson.end <= end
            for row, aud in windows
            if _in_force(row, lesson.day) and _reaches(aud, lesson, ctx, need_subject=True)
            for day, start, end in row.values.get("hours", ())
        ) or any(
            lesson.start >= row.start_min and lesson.end <= row.end_min
            for row, aud in outside
            if _in_force(row, lesson.day) and _reaches(aud, lesson, ctx, need_subject=True)
        )

    reached = _scoped(fact, lessons, ctx, need_subject=True)
    bad = [lesson for lesson in reached if not is_open(lesson)]
    return _result("window", len(reached), len(bad), [_lesson_label(item) for item in bad])


def _check_hours(fact: RuleFact, lessons, facts, ctx) -> dict:
    by_week: dict[tuple[int, int], list[Lesson]] = defaultdict(list)
    for lesson in _scoped(fact, lessons, ctx, require_teacher=True):
        by_week[_iso_week(lesson.day)].append(lesson)
    low, high = fact.values.get("low"), fact.values.get("high")
    proportional = bool(fact.values.get("proportional"))
    school_days: dict[tuple[int, int], set[date]] = defaultdict(set)
    for lesson in lessons:
        if _in_force(fact, lesson.day):
            school_days[_iso_week(lesson.day)].add(lesson.day)
    n = len(fact.weekdays) if fact.weekdays else 5
    violations = shorts = 0
    samples: list[str] = []
    weeks = sorted(set(by_week) | set(school_days))
    for week in weeks:
        unique = {(lesson.day, lesson.start, lesson.end) for lesson in by_week.get(week, ())}
        total = sum(end - start for _, start, end in unique)
        k = min(len(school_days.get(week, ())), n)
        low_limit = _proportional_share(low, k, n) if low is not None and proportional else low
        high_limit = _proportional_share(high, k, n) if high is not None and proportional else high
        if low_limit is not None and total < low_limit:
            shorts += 1
        elif high_limit is not None and total > high_limit:
            violations += 1
            if len(samples) < 5:
                samples.append(f"{week[0]}-W{week[1]:02d} {total}>{high_limit}")
    return _result("hours", len(weeks), violations, samples, short_weeks=shorts)


def _check_days(fact: RuleFact, lessons, facts, ctx) -> dict:
    by_week: dict[tuple[int, int], set[date]] = defaultdict(set)
    for lesson in _scoped(fact, lessons, ctx, require_teacher=True):
        by_week[_iso_week(lesson.day)].add(lesson.day)
    maximum = int(fact.values.get("max_days", 0) or 0)
    over = [week for week in sorted(by_week) if len(by_week[week]) > maximum]
    samples = [f"{week[0]}-W{week[1]:02d} {len(by_week[week])}>{maximum}" for week in over]
    return _result("days", len(by_week), len(over), samples)


def _check_limit(fact: RuleFact, lessons, facts, ctx) -> dict:
    by_day: dict[date, list[Lesson]] = defaultdict(list)
    for lesson in _scoped(fact, lessons, ctx, need_subject=True):
        by_day[lesson.day].append(lesson)
    maximum = int(fact.values.get("maximum", 0) or 0)
    over: list[date] = []
    samples: list[str] = []
    for day in sorted(by_day):
        peak = _peak_overlap(by_day[day])
        if peak > maximum:
            over.append(day)
            if len(samples) < 5:
                samples.append(f"{day.isoformat()} peak {peak}>{maximum}")
    return _result("limit", len(by_day), len(over), samples)


def _check_forbidden(fact: RuleFact, lessons, facts, ctx) -> dict:
    rooms = {fold_text(room) for room in fact.rooms}
    reached = _scoped(fact, lessons, ctx)
    bad = [lesson for lesson in reached if fold_text(lesson.room) in rooms]
    return _result("forbidden", len(reached), len(bad), [_lesson_label(item) for item in bad])


def _check_preferred(fact: RuleFact, lessons, facts, ctx) -> dict:
    rooms = {fold_text(room) for room in fact.rooms}
    reached = _scoped(fact, lessons, ctx)
    inside = sum(1 for lesson in reached if fold_text(lesson.room) in rooms)
    return _result("preferred", len(reached), 0, [], inside=inside)


def _check_fixed(fact: RuleFact, lessons, facts, ctx) -> dict:
    aud = _audience(fact)
    by_day: dict[date, list[Lesson]] = defaultdict(list)
    for lesson in lessons:
        if _in_force(fact, lesson.day):
            by_day[lesson.day].append(lesson)
    asked = int(fact.values.get("asked", 0) or 0)
    given = missing = 0
    samples: list[str] = []
    for day in sorted(by_day):
        inside = [
            lesson
            for lesson in by_day[day]
            if _reaches(aud, lesson, ctx)
            and lesson.start >= fact.start_min
            and lesson.end <= fact.end_min
        ]
        given += len(inside)
        day_missing = max(0, asked - len(inside))
        if day_missing:
            missing += day_missing
            if len(samples) < 5:
                samples.append(f"{day.isoformat()}: missing {day_missing}")
    return _result("fixed", len(by_day), 0, samples, missing=missing, given=given)


def _check_reported(fact: RuleFact, lessons, facts, ctx) -> dict:
    return _result(fact.kind, len(_scoped(fact, lessons, ctx)), 0, [])


def _specificity(aud) -> int:
    for level, present in ((0, aud[1] or aud[2]), (1, aud[0]), (2, aud[4]), (3, aud[3])):
        if present:
            return level
    return 4


def _required_results(required, exceptions, lessons, ctx) -> dict[Any, list[dict]]:
    entries = [(index, fact, aud) for index, (fact, aud) in enumerate(required)]
    levels = {index: _specificity(aud) for index, _, aud in entries}
    reached = {index: 0 for index, _, _ in entries}
    violations = {index: 0 for index, _, _ in entries}
    samples: dict[int, list[str]] = {index: [] for index, _, _ in entries}
    for lesson in lessons:
        reaching = []
        for index, fact, aud in entries:
            if _in_force(fact, lesson.day) and _reaches(aud, lesson, ctx):
                reached[index] += 1
                reaching.append((index, fact))
        if not reaching:
            continue
        best = min(levels[index] for index, _ in reaching)
        most = [(index, fact) for index, fact in reaching if levels[index] == best]
        rooms = {fold_text(room) for _, fact in most for room in fact.rooms}
        if fold_text(lesson.room) in rooms:
            continue
        if any(
            _in_force(exc, lesson.day)
            and exc.values.get("other_rooms")
            and _reaches(aud, lesson, ctx)
            for exc, aud in exceptions
        ):
            continue
        for index, _ in most:
            violations[index] += 1
            if len(samples[index]) < 5:
                samples[index].append(_lesson_label(lesson))
    results: dict[Any, list[dict]] = {}
    for index, fact, _ in entries:
        results.setdefault(fact.id, []).append(
            _result("required", reached[index], violations[index], samples[index])
        )
    return results


def _reserved_results(reserved, lessons, ctx) -> dict[Any, list[dict]]:
    entries = [(fact, aud, {fold_text(room) for room in fact.rooms}) for fact, aud in reserved]
    results: dict[Any, list[dict]] = {}
    for fact, _, rooms in entries:
        reached = [
            lesson
            for lesson in lessons
            if _in_force(fact, lesson.day) and fold_text(lesson.room) in rooms
        ]
        bad = [
            lesson
            for lesson in reached
            if not any(
                fold_text(lesson.room) in other_rooms
                and _in_force(other, lesson.day)
                and _reaches(other_aud, lesson, ctx)
                for other, other_aud, other_rooms in entries
            )
        ]
        results.setdefault(fact.id, []).append(
            _result("reserved", len(reached), len(bad), [_lesson_label(item) for item in bad])
        )
    return results


def _computers_result(exceptions, lessons, ctx) -> dict:
    checked = violations = 0
    samples: list[str] = []
    for lesson in lessons:
        if fold_text(lesson.subject) not in ctx[1]:
            continue
        checked += 1
        if ctx[2].get(fold_text(lesson.room), 0) > 0:
            continue
        if any(
            _in_force(exc, lesson.day)
            and exc.values.get("without_computers")
            and _reaches(aud, lesson, ctx)
            for exc, aud in exceptions
        ):
            continue
        violations += 1
        if len(samples) < 5:
            samples.append(_lesson_label(lesson))
    return _result("computers", checked, violations, samples)


_RULE_CHECKERS: dict[str, Callable[..., dict]] = {
    "unavailable": _check_closed,
    "no_lessons": _check_closed,
    "hold": _check_hold,
    "swap": _check_swap,
    "window": _check_window,
    "hours": _check_hours,
    "days": _check_days,
    "limit": _check_limit,
    "forbidden": _check_forbidden,
    "preferred": _check_preferred,
    "fixed": _check_fixed,
    "block": _check_reported,
    "margin": _check_reported,
    "balance": _check_reported,
    "priority": _check_reported,
    "exception": _check_reported,
}


def check_rules(
    lessons: Sequence[Lesson],
    facts: Sequence[RuleFact],
    context: CheckContext | None,
) -> dict[Any, list[dict]]:
    """Check active, confirmed facts; each id holds one result per fact."""
    ctx = _fold_context(context)
    active = [fact for fact in facts if fact.active and fact.confirmed]
    results: dict[Any, list[dict]] = {}
    for fact in active:
        if fact.kind in _ROOM_KINDS and not fact.rooms:
            raise ValueError(f"Rule {fact.id!r} has no rooms")
    required = [(fact, _audience(fact)) for fact in active if fact.kind == "required"]
    reserved = [(fact, _audience(fact)) for fact in active if fact.kind == "reserved"]
    exceptions = [(fact, _audience(fact)) for fact in active if fact.kind == "exception"]
    if required:
        for key, items in _required_results(required, exceptions, lessons, ctx).items():
            results.setdefault(key, []).extend(items)
    if reserved:
        for key, items in _reserved_results(reserved, lessons, ctx).items():
            results.setdefault(key, []).extend(items)
    results["COMPUTERS"] = [_computers_result(exceptions, lessons, ctx)]
    for fact in active:
        if fact.kind in {"required", "reserved"}:
            continue
        checker = _RULE_CHECKERS.get(fact.kind)
        if checker is None:
            raise ValueError(f"Unknown rule fact kind {fact.kind!r}")
        results.setdefault(fact.id, []).append(checker(fact, lessons, active, ctx))
    return results


# --- Checks: blocks, class hours, groups and gaps ---


def _grid_indexes(grid: Sequence[Any], start: int, end: int) -> list[int]:
    return [
        index
        for index, period in enumerate(grid)
        if _minutes_of(period.start) < end and start < _minutes_of(period.end)
    ]


def _building_turns(choices: SchoolChoices, building: str | None):
    if building is not None:
        folded = fold_text(building)
        for key, turns in choices.lunch_turns.items():
            if fold_text(key) == folded and turns:
                return tuple((int(start), int(end)) for start, end in turns)
    return None


def _lunch_intervals(choices: SchoolChoices, building: str | None) -> tuple[tuple[int, int], ...]:
    turns = _building_turns(choices, building)
    return turns if turns is not None else (choices.lunch_window,)


def _lesson_side(intervals: Sequence[tuple[int, int]], start: int, end: int) -> bool:
    before = any(item_end <= start for _, item_end in intervals)
    after = any(item_start >= end for item_start, _ in intervals)
    return before and after


def _longest_free(intervals: Sequence[tuple[int, int]], window_start: int, window_end: int) -> int:
    cursor = window_start
    longest = 0
    for start, end in sorted(intervals):
        if end <= window_start or start >= window_end:
            continue
        if start > cursor:
            longest = max(longest, min(start, window_end) - cursor)
        cursor = max(cursor, min(end, window_end))
        if cursor >= window_end:
            break
    return max(longest, window_end - cursor)


def _busy_minutes(intervals: Sequence[tuple[int, int]]) -> int:
    """Minutes covered by the intervals; the minutes that two of them share count once."""
    busy = covered = 0
    for start, end in sorted(intervals):
        busy += max(0, end - max(start, covered))
        covered = max(covered, end)
    return busy


def _has_free_lunch(intervals, choices: SchoolChoices, building) -> bool:
    turns = _building_turns(choices, building)
    if turns is not None:
        return any(
            all(not (start < turn_end and turn_start < end) for start, end in intervals)
            for turn_start, turn_end in turns
        )
    window_start, window_end = choices.lunch_window
    return _longest_free(intervals, window_start, window_end) >= choices.lunch_minutes


def _group_hours_by_class(
    groups: Sequence[GroupFact], group_hours: Sequence[GroupHour]
) -> dict[str, dict[date, list[tuple[int, int]]]]:
    members = {group.id: {fold_text(name) for name, _ in group.members} for group in groups}
    by_class: dict[str, dict[date, list[tuple[int, int]]]] = defaultdict(lambda: defaultdict(list))
    for hour in group_hours:
        if hour.group_id not in members:
            raise ValueError(f"Group {hour.group_id!r} not found for group hour")
        for cls in members[hour.group_id]:
            by_class[cls][hour.day].append((hour.start, hour.end))
    return by_class


def check_class_hours(
    lessons: Sequence[Lesson],
    choices: SchoolChoices,
    groups: Sequence[GroupFact] = (),
    group_hours: Sequence[GroupHour] = (),
) -> dict:
    """Per class: day and week minute limits and a free lunch on every class day.

    The rules count the lessons of the class, as the generator does. The days that break
    them only with the hours of a group are counted apart: they reach some students, who
    leave the class lesson when the group meets at the same time.
    """
    by_class = defaultdict(lambda: defaultdict(list))
    buildings: dict[tuple[str, date], str] = {}
    for lesson in lessons:
        for cls in lesson.classes:
            by_class[cls][lesson.day].append((lesson.start, lesson.end))
            if lesson.building is not None and (cls, lesson.day) not in buildings:
                buildings[(cls, lesson.day)] = lesson.building
    extra: dict[tuple[str, date], list[tuple[int, int]]] = {}
    for folded_cls, days in _group_hours_by_class(groups, group_hours).items():
        cls = next((name for name in by_class if fold_text(name) == folded_cls), folded_cls)
        for day, intervals in days.items():
            extra[(cls, day)] = intervals
            by_class[cls].setdefault(day, [])
    day_over = week_over = lunch_missing = group_day_over = group_no_lunch = 0
    samples: list[str] = []
    for cls in sorted(by_class):
        week_minutes: dict[tuple[int, int], int] = defaultdict(int)
        for day in sorted(by_class[cls]):
            intervals = by_class[cls][day]
            minutes = sum(end - start for start, end in intervals)
            week_minutes[_iso_week(day)] += minutes
            group = extra.get((cls, day), [])
            with_group = _busy_minutes([*intervals, *group])
            group_day_over += minutes <= choices.max_day_minutes < with_group
            if minutes > choices.max_day_minutes:
                day_over += 1
                if len(samples) < 5:
                    samples.append(
                        f"{cls} {day.isoformat()} day {minutes}>{choices.max_day_minutes}"
                    )
            building = buildings.get((cls, day))
            free = _has_free_lunch(intervals, choices, building)
            group_no_lunch += free and not _has_free_lunch([*intervals, *group], choices, building)
            if not free:
                lunch_missing += 1
                if len(samples) < 5:
                    samples.append(f"{cls} {day.isoformat()} no free lunch")
        for week in sorted(week_minutes):
            total = week_minutes[week]
            if total > choices.max_week_minutes:
                week_over += 1
                if len(samples) < 5:
                    samples.append(
                        f"{cls} {week[0]}-W{week[1]:02d} week {total}>{choices.max_week_minutes}"
                    )
    return _result(
        "class_hours",
        len(by_class),
        day_over + week_over + lunch_missing,
        samples,
        day_over=day_over,
        week_over=week_over,
        no_free_lunch=lunch_missing,
        group_day_over=group_day_over,
        group_no_free_lunch=group_no_lunch,
    )


def _runs(indexes: Sequence[int]) -> list[int]:
    lengths: list[int] = []
    previous: int | None = None
    for index in sorted(set(indexes)):
        if previous is not None and index == previous + 1:
            lengths[-1] += 1
        else:
            lengths.append(1)
        previous = index
    return lengths


def _concentrated_result(lessons: Sequence[Lesson], choices: SchoolChoices) -> dict:
    """One class ends before the next begins, for one teacher and concentrated subject.

    Classes taught together are one unit: their hours are the same lesson.
    """
    concentrated = {fold_text(subject) for subject in choices.concentrated_subjects}
    taught: dict[tuple[str, str], dict[tuple[date, int, int], set[str]]] = defaultdict(
        lambda: defaultdict(set)
    )
    for lesson in lessons:
        subject = fold_text(lesson.subject)
        if subject in concentrated:
            hour = (lesson.day, lesson.start, lesson.end)
            taught[(fold_text(lesson.teacher), subject)][hour].update(lesson.classes)
    reached = violations = split = 0
    samples: list[str] = []
    for (teacher, subject), hours in sorted(taught.items()):
        spans: dict[tuple[str, ...], list[tuple[date, int, int]]] = defaultdict(list)
        for hour in sorted(hours):
            spans[tuple(sorted(hours[hour]))].append(hour)
        reached += len(spans)
        units = Counter(name for unit in spans for name in unit)
        split += sum(count > 1 for count in units.values())
        for (first, own), (second, other) in combinations(spans.items(), 2):
            # Units come in the order of their first hour.
            if other[0][:2] < (own[-1][0], own[-1][2]):
                violations += 1
                if len(samples) < 5:
                    samples.append(f"{teacher} {subject}: {first} vs {second}")
    return _result("concentrated", reached, violations, samples, split_classes=split)


def check_blocks(
    lessons: Sequence[Lesson],
    facts: Sequence[RuleFact],
    grids: Mapping[str, Sequence[Any]],
    choices: SchoolChoices,
    context: CheckContext | None,
) -> dict:
    """Blocks of technological subjects, lunch splits and concentrated subjects."""
    ctx = _fold_context(context)
    block_facts = [
        (fact, _audience(fact), fact.values)
        for fact in facts
        if fact.kind == "block" and fact.active and fact.confirmed
    ]
    groups: dict[tuple[int, str, date], list[Lesson]] = defaultdict(list)
    for lesson in lessons:
        if fold_text(lesson.subject) in ctx[0]:
            for cls in lesson.classes:
                groups[(lesson.assignment_id, cls, lesson.day)].append(lesson)
    evaluated = violations = single_runs = long_runs = over_day = lunch_splits = 0
    samples: list[str] = []
    for (assignment_id, cls, day), group_lessons in sorted(
        groups.items(), key=lambda item: (item[0][2], str(item[0][0]), item[0][1])
    ):
        indexes: list[int] = []
        for lesson in group_lessons:
            grid = grids.get(fold_text(lesson.building or ""))
            if not grid:
                raise ValueError(f"Unknown building {lesson.building!r} for lesson {lesson.key!r}")
            lesson_indexes = _grid_indexes(grid, lesson.start, lesson.end)
            if not lesson_indexes:
                raise ValueError(
                    f"Lesson {lesson.key!r} is outside the grid of building {lesson.building!r}"
                )
            indexes.extend(lesson_indexes)
        evaluated += 1
        by_start = sorted(group_lessons, key=lambda lesson: lesson.start)
        first = by_start[0]
        maximums: list[int] = []
        both_shifts = False
        for fact, aud, values in block_facts:
            if not _in_force(fact, day):
                continue
            if not _aud_matches(aud, first.teacher, (cls,), first.subject, ctx):
                continue
            if values.get("maximum") is not None:
                maximums.append(int(values["maximum"]))
            if values.get("both_shifts"):
                both_shifts = True
        limit = min(maximums) if maximums else 4
        runs = _runs(indexes)
        single_runs += sum(1 for run in runs if run == 1)
        has_long = any(run > limit for run in runs)
        has_over = len(set(indexes)) > limit
        lunch_split = False
        if not both_shifts:
            building = next((lesson.building for lesson in by_start if lesson.building), None)
            intervals = [(lesson.start, lesson.end) for lesson in group_lessons]
            lunches = _lunch_intervals(choices, building)
            lunch_split = bool(lunches) and all(
                _lesson_side(intervals, start, end) for start, end in lunches
            )
        long_runs += int(has_long)
        over_day += int(has_over)
        lunch_splits += int(lunch_split)
        if has_long or has_over or lunch_split:
            violations += 1
            if len(samples) < 5:
                samples.append(
                    f"{assignment_id} {cls} {day.isoformat()}: runs {runs} limit {limit}"
                    f"{' lunch' if lunch_split else ''}"
                )
    concentrated = _concentrated_result(lessons, choices)
    return {
        "blocks": _result(
            "block",
            evaluated,
            violations,
            samples,
            long_runs=long_runs,
            over_day=over_day,
            lunch_splits=lunch_splits,
            single_runs=single_runs,
        ),
        "concentrated": concentrated,
    }


def _overlaps_hour(lesson: Lesson, hour: GroupHour) -> bool:
    return lesson.start < hour.end and hour.start < lesson.end


def check_groups(
    groups: Sequence[GroupFact],
    group_hours: Sequence[GroupHour],
    lessons: Sequence[Lesson],
) -> dict[Any, dict]:
    """Busy teacher, room and classes for each group hour, plus minutes per ISO week."""
    by_group: dict[Any, list[GroupHour]] = defaultdict(list)
    known_groups = {group.id for group in groups}
    for hour in group_hours:
        if hour.group_id not in known_groups:
            raise ValueError(f"Group {hour.group_id!r} not found for group hour")
        by_group[hour.group_id].append(hour)
    lessons_by_day: dict[date, list[Lesson]] = defaultdict(list)
    for lesson in lessons:
        lessons_by_day[lesson.day].append(lesson)
    results: dict[Any, dict] = {}
    for group in groups:
        hours = by_group.get(group.id, [])
        teacher, room, subject = (
            fold_text(group.teacher),
            fold_text(group.room),
            fold_text(group.subject),
        )
        members = [(fold_text(cls), bool(linked)) for cls, linked in group.members]
        violations = 0
        samples: list[str] = []
        week_minutes: dict[tuple[int, int], int] = defaultdict(int)
        for hour in sorted(hours, key=lambda item: (item.day, item.start, item.end)):
            week_minutes[_iso_week(hour.day)] += hour.end - hour.start
            day_lessons = lessons_by_day.get(hour.day, [])
            base = f"{group.id} {hour.day.isoformat()} {hour.start}-{hour.end}"
            issues: list[str] = []
            if any(
                fold_text(lesson.teacher) == teacher and _overlaps_hour(lesson, hour)
                for lesson in day_lessons
            ):
                issues.append(f"teacher {group.teacher} busy")
            if any(
                fold_text(lesson.room) == room and _overlaps_hour(lesson, hour)
                for lesson in day_lessons
            ):
                issues.append(f"room {group.room} busy")
            for cls, linked in members:
                overlapping = [
                    lesson
                    for lesson in day_lessons
                    if _overlaps_hour(lesson, hour)
                    and any(fold_text(name) == cls for name in lesson.classes)
                ]
                if overlapping and not (
                    linked
                    and any(
                        fold_text(lesson.subject) == subject
                        and lesson.start == hour.start
                        and lesson.end == hour.end
                        for lesson in overlapping
                    )
                ):
                    issues.append(f"class {cls} has a lesson")
            violations += len(issues)
            for issue in issues:
                if len(samples) < 5:
                    samples.append(f"{base}: {issue}")
        labels = {
            f"{week[0]}-W{week[1]:02d}": minutes for week, minutes in sorted(week_minutes.items())
        }
        results[group.id] = _result(
            "group",
            len(hours),
            violations,
            samples,
            week_minutes=labels,
            weeks_missing=sum(
                1 for minutes in week_minutes.values() if minutes < group.week_minutes
            ),
        )
    return results


def class_gap_hours(
    lessons: Sequence[Lesson],
    grids: Mapping[str, Sequence[Any]],
    choices: SchoolChoices,
    groups: Sequence[GroupFact] = (),
    group_hours: Sequence[GroupHour] = (),
    classes: Sequence[str] | None = None,
) -> dict[str, int]:
    """Free grid periods between a class's first and last lesson or group hour, minus lunch."""
    wanted = None if classes is None else {fold_text(name) for name in classes}
    by_class: dict[str, dict[date, list[Lesson]]] = defaultdict(lambda: defaultdict(list))
    for lesson in lessons:
        for cls in lesson.classes:
            if wanted is None or fold_text(cls) in wanted:
                by_class[cls][lesson.day].append(lesson)
    group_intervals = _group_hours_by_class(groups, group_hours)
    total_free = days_two = 0
    for cls in sorted(by_class):
        for day in sorted(by_class[cls]):
            day_lessons = sorted(by_class[cls][day], key=lambda item: (item.start, item.end))
            day_hours = group_intervals.get(fold_text(cls), {}).get(day, ())
            building = next((lesson.building for lesson in day_lessons if lesson.building), None)
            grid = grids.get(fold_text(building or ""))
            if not grid:
                raise ValueError(
                    f"Unknown building {building!r} for class {cls!r} on {day.isoformat()}"
                )
            indexes: list[int] = []
            occupied: set[int] = set()
            for lesson in day_lessons:
                lesson_indexes = _grid_indexes(grid, lesson.start, lesson.end)
                if not lesson_indexes:
                    raise ValueError(
                        f"Lesson {lesson.key!r} is outside the grid of building {building!r}"
                    )
                indexes.extend(lesson_indexes)
                occupied.update(lesson_indexes)
            for start, end in day_hours:
                hour_indexes = _grid_indexes(grid, start, end)
                if not hour_indexes:
                    raise ValueError(
                        f"Group hour {start}-{end} is outside the grid of building {building!r}"
                    )
                indexes.extend(hour_indexes)
                occupied.update(hour_indexes)
            first_index, last_index = min(indexes), max(indexes)
            free = sum(1 for index in range(first_index + 1, last_index) if index not in occupied)
            if free > 0:
                intervals = [(lesson.start, lesson.end) for lesson in day_lessons] + list(day_hours)
                lunches = _lunch_intervals(choices, building)
                if any(_lesson_side(intervals, start, end) for start, end in lunches):
                    free -= 1
            total_free += free
            days_two += int(free >= 2)
    return {"hours": total_free, "days_with_two_or_more": days_two}
