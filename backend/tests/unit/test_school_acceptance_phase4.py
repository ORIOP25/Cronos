from __future__ import annotations

import ast
from datetime import date, timedelta
from pathlib import Path

import pytest

from scripts.school_acceptance_phase3 import parse_grid_sheet
from scripts.school_acceptance_phase4 import (
    CheckContext,
    GroupFact,
    GroupHour,
    Lesson,
    RuleFact,
    SchoolChoices,
    SchoolRules,
    check_blocks,
    check_class_hours,
    check_groups,
    check_rules,
    class_gap_hours,
    read_school_rules,
    rule_bodies,
)

SHIFT_BEFORE = date(2026, 1, 1)
GRID_ROWS = [
    {"Local": "Sala 1", "Linha/slot": 1, "Início": "08:30", "Fim": "09:20"},
    {"Local": "Sala 1", "Linha/slot": 2, "Início": "09:30", "Fim": "10:20"},
    {"Local": "Sala 1", "Linha/slot": 3, "Início": "10:30", "Fim": "11:20"},
    {"Local": "Sala 1", "Linha/slot": 4, "Início": "11:30", "Fim": "12:20"},
    {"Local": "Sala 1", "Linha/slot": 5, "Início": "13:30", "Fim": "14:20"},
    {"Local": "Sala 1", "Linha/slot": 6, "Início": "14:30", "Fim": "15:20"},
    {"Local": "Sala 1", "Linha/slot": 7, "Início": "15:30", "Fim": "16:20"},
]


def _rule(**overrides):
    base = {
        "id": "R1",
        "tipo": "bloqueio",
        "ativa": True,
        "periodo": "permanente",
        "docente": "P1",
        "turmas": ["10A"],
    }
    base.update(overrides)
    return base


def _read(rows=(), room_rows=(), choices=None):
    cfg = {
        "regras_configuraveis": list(rows),
        "folhas_operacionais": {"02_REGRAS_SALAS": list(room_rows)},
    }
    return read_school_rules(cfg, choices or SchoolChoices(), {}, SHIFT_BEFORE)


def _lesson(
    key="L1",
    *,
    assignment_id=1,
    classes=("10A",),
    teacher="P1",
    subject="Matemática",
    room="Sala 1",
    building="Sala 1",
    day=date(2026, 3, 2),
    start=510,
    end=560,
    modules=(),
):
    return Lesson(
        key=key,
        assignment_id=assignment_id,
        classes=tuple(classes),
        teacher=teacher,
        subject=subject,
        room=room,
        building=building,
        day=day,
        start=start,
        end=end,
        modules=frozenset(modules),
    )


# --- Part 1: types, choices and reading the school's words ---


def test_school_choices_defaults_and_from_mapping():
    assert SchoolChoices().max_day_minutes == 420
    choices = SchoolChoices.from_mapping(
        {
            "shift_days": 3,
            "lunch_turns": {"Sala 1": [[780, 840], [840, 900]]},
            "lunch_window": [750, 870],
            "lunch_minutes": 60,
            "concentrated_subjects": ["Matemática"],
            "max_day_minutes": 360,
            "max_week_minutes": 1800,
        }
    )
    assert choices.shift_days == 3
    assert choices.lunch_turns == {"Sala 1": ((780, 840), (840, 900))}
    assert choices.lunch_window == (750, 870)
    assert choices.concentrated_subjects == ("Matemática",)
    assert (choices.max_day_minutes, choices.max_week_minutes) == (360, 1800)


def test_bloqueio_reads_unavailable_with_building_and_closed_hours():
    rules = _read(
        [
            _rule(
                id="R1",
                tipo="bloqueio",
                docente=None,
                docentes=["P1", "P2"],
                turmas=["10A"],
                **{"local bloqueio": "Sala 1", "hora início": 510, "hora fim": 620},
            )
        ]
    )
    assert isinstance(rules, SchoolRules)
    [fact] = rules.facts
    assert (fact.id, fact.kind, fact.active, fact.confirmed) == (
        "R1",
        "unavailable",
        True,
        True,
    )
    assert fact.teachers == ("P1", "P2")
    assert fact.classes == ("10A",)
    assert fact.building == "Sala 1"
    assert (fact.start_min, fact.end_min) == (510, 620)


def test_swap_reads_origin_destination_and_destination_building():
    rules = _read(
        [
            _rule(
                id="R2",
                tipo="troca_disponibilidade",
                periodo="temporario",
                início="2026-03-02",
                fim="2026-03-03",
                **{"data origem": "2026-03-02", "data destino": "2026-03-03"},
                **{"local destino": "Sala 1"},
            )
        ]
    )
    [fact] = rules.facts
    assert fact.kind == "swap"
    assert fact.values == {"from_date": date(2026, 3, 2), "to_date": date(2026, 3, 3)}
    assert fact.building == "Sala 1"
    assert fact.teachers == ("P1",)


def test_disciplina_without_module_is_no_lessons_and_with_module_is_hold():
    no_module, hold = _read(
        [
            _rule(id="R1", tipo="disciplina", disciplina="Matemática"),
            _rule(
                id="R2",
                tipo="disciplina",
                disciplina="Matemática",
                módulo="M1",
                turmas=["10A"],
            ),
        ]
    ).facts
    assert no_module.kind == "no_lessons"
    assert no_module.subjects == ("Matemática",)
    assert hold.kind == "hold"
    assert hold.values == {"module": "M1"}
    assert hold.subjects == ("Matemática",)


@pytest.mark.parametrize(
    ("modo", "tempos", "maximo", "low", "high"),
    [
        ("exato", 12, None, 720, 720),
        ("minimo", 10, None, 600, None),
        ("maximo", 14, None, None, 840),
        ("intervalo", 10, 14, 600, 840),
    ],
)
def test_carga_modes_become_hours_in_minutes(modo, tempos, maximo, low, high):
    [fact] = _read(
        [
            _rule(
                id="R1",
                tipo="carga",
                modo=modo,
                tempos=tempos,
                proporcional=True,
                **{"tempos máximo": maximo},
            )
        ]
    ).facts
    assert fact.kind == "hours"
    assert fact.values["proportional"] is True
    assert fact.values.get("low") == low
    assert fact.values.get("high") == high
    assert fact.teachers == ("P1",)


def test_carga_with_um_dia_also_reads_teacher_days():
    rules = _read([_rule(id="R1", tipo="carga", modo="exato", tempos=12, **{"um dia": True})])
    assert [fact.kind for fact in rules.facts] == ["hours", "days"]
    hours, days = rules.facts
    assert hours.id == "R1"
    assert days.id != hours.id
    assert days.values == {"max_days": 1}
    assert days.teachers == ("P1",)


def test_dias_letivos_reads_max_days():
    [fact] = _read([_rule(id="R1", tipo="dias_letivos", tempos=4)]).facts
    assert fact.kind == "days"
    assert fact.values == {"max_days": 4}


def test_cargo_with_teacher_reads_margin_percent_and_reduzir_is_100():
    fact, reduced = _read(
        [
            _rule(id="R1", tipo="cargo", modo="geral", tempos=80),
            _rule(id="R2", tipo="cargo", docente="P2", modo="reduzir", tempos=70),
        ]
    ).facts
    assert fact.kind == "margin"
    assert fact.values == {"percent": 80}
    assert reduced.values == {"percent": 100}


def test_tecnologia_reads_block_maximum_with_both_shifts():
    [fact] = _read([_rule(id="R1", tipo="tecnologia", tempos=4)]).facts
    assert fact.kind == "block"
    assert fact.values == {"maximum": 4, "both_shifts": True}


def test_flexibilidade_reads_block_and_exception_values_together():
    rules = _read(
        [
            _rule(
                id="R1",
                tipo="flexibilidade",
                **{
                    "blocos de dois": True,
                    "salas alternativas": True,
                    "sem computadores": True,
                },
            )
        ]
    )
    assert [fact.kind for fact in rules.facts] == ["block", "exception"]
    block, exception = rules.facts
    assert block.values == {"minimum": 2}
    assert exception.values == {"other_rooms": True, "without_computers": True}


def test_desporto_without_outside_activity_reads_one_window_per_rule():
    grids = parse_grid_sheet(GRID_ROWS)
    cfg = {
        "regras_configuraveis": [
            _rule(
                id="R1",
                tipo="desporto",
                docente=None,
                local="Sala 1",
                **{"janelas semanais": {"segunda": [1, 2], "quarta": [5]}},
            )
        ]
    }
    rules = read_school_rules(cfg, SchoolChoices(), grids, SHIFT_BEFORE)
    [fact] = rules.facts
    assert fact.kind == "window"
    assert fact.teachers == ()
    assert fact.building == "Sala 1"
    assert fact.classes == ("10A",)
    assert fact.values == {"hours": ((0, 510, 620), (2, 810, 860))}


def test_desporto_with_outside_activity_reads_one_fixed_fact_per_weekday():
    grids = parse_grid_sheet(GRID_ROWS)
    cfg = {
        "regras_configuraveis": [
            _rule(
                id="R1",
                tipo="desporto",
                local="Sala 1",
                **{
                    "atividade exterior": True,
                    "janelas semanais": {"segunda": [1, 2], "quarta": [5]},
                },
            )
        ]
    }
    rules = read_school_rules(cfg, SchoolChoices(), grids, SHIFT_BEFORE)
    assert [fact.kind for fact in rules.facts] == ["fixed", "fixed"]
    monday, wednesday = rules.facts
    assert monday.weekdays == (0,)
    assert monday.values == {"outside": True, "asked": 2}
    assert (monday.start_min, monday.end_min) == (510, 620)
    assert monday.building == "Sala 1"
    assert monday.teachers == ("P1",)
    assert wednesday.weekdays == (2,)
    assert wednesday.values == {"outside": True, "asked": 1}
    assert (wednesday.start_min, wednesday.end_min) == (810, 860)


def test_janela_limit_required_balance_and_priority_become_facts():
    facts = _read(
        [
            _rule(
                id="R1",
                tipo="janela",
                tempos=2,
                **{"hora início": 600, "hora fim": 660},
            ),
            _rule(id="R2", tipo="simultaneidade", tempos=2, disciplina="Matemática"),
            _rule(id="R3", tipo="sala_obrigatoria", sala="Sala 1"),
            _rule(id="R4", tipo="equilibrio", tempos=3),
            _rule(id="R5", tipo="prioridade", turmas=["10A"]),
        ]
    ).facts
    fixed, limit, required, balance, priority = facts
    assert fixed.kind == "fixed"
    assert fixed.values == {"asked": 2, "outside": False}
    assert (fixed.start_min, fixed.end_min) == (600, 660)
    assert limit.kind == "limit" and limit.values == {"maximum": 2}
    assert required.kind == "required" and required.rooms == ("Sala 1",)
    assert balance.kind == "balance" and balance.values == {"maximum_hours": 3}
    assert priority.kind == "priority"


def test_school_settings_are_returned_apart_and_unknown_tipo_raises():
    rules = _read(
        [
            _rule(id="R1", tipo="reuniao"),
            _rule(id="R2", tipo="turma_seguida"),
            _rule(id="R3", tipo="uma_disciplina_dia"),
            _rule(id="R4", tipo="continuidade"),
            _rule(id="R5", tipo="turno"),
            _rule(id="R6", tipo="cargo", docente=None, modo="geral", tempos=80),
            _rule(id="R7", tipo="carga", docente=None, modo="exato", tempos=12),
        ]
    )
    assert rules.facts == ()
    assert rules.settings == tuple(
        (f"R{i}", tipo)
        for i, tipo in enumerate(
            [
                "reuniao",
                "turma_seguida",
                "uma_disciplina_dia",
                "continuidade",
                "turno",
                "cargo",
                "carga",
            ],
            start=1,
        )
    )
    with pytest.raises(ValueError, match="R9"):
        _read([_rule(id="R9", tipo="desconhecido")])


def test_temporary_rules_shift_days_only_when_their_date_is_before_shift_before():
    choices = SchoolChoices(shift_days=7)
    early, late, permanent = _read(
        [
            _rule(
                id="R1",
                tipo="bloqueio",
                periodo="temporario",
                início="2025-12-20",
                fim="2025-12-31",
            ),
            _rule(
                id="R2",
                tipo="bloqueio",
                periodo="temporario",
                início="2026-01-01",
                fim="2026-01-10",
            ),
            _rule(id="R3", tipo="bloqueio", periodo="permanente", início="2025-12-20"),
        ],
        choices=choices,
    ).facts
    assert (early.start, early.end) == (date(2025, 12, 27), date(2026, 1, 7))
    assert (late.start, late.end) == (date(2026, 1, 1), date(2026, 1, 10))
    assert permanent.start == date(2025, 12, 20)


def test_room_rules_read_kinds_audience_and_confirmation():
    facts = _read(
        room_rows=[
            {
                "id": "S1",
                "Força": "Proibida",
                "Natureza": "Principal",
                "estado": "Confirmado",
                "docentes": ["P1"],
                "Sala(s)": ["Sala 1"],
            },
            {
                "id": "S2",
                "Força": "Obrigatória",
                "Natureza": "Principal",
                "estado": "Por confirmar",
                "docentes": ["P1"],
                "Sala(s)": ["Sala 1"],
                "Válida desde": "2026-03-02",
            },
            {
                "id": "S3",
                "Força": "Preferida",
                "Natureza": "Natureza exclusiva",
                "estado": "Confirmado",
                "turmas": ["10A"],
                "Sala(s)": ["Sala 1"],
            },
            {
                "id": "S4",
                "Força": "Preferida",
                "Natureza": "Principal",
                "estado": "Confirmado",
                "turmas": ["10A"],
                "disciplina": "Matemática",
                "componente": "Tecnológica",
                "Sala(s)": ["Sala 1"],
            },
        ]
    ).facts
    forbidden, required, reserved, preferred = facts
    assert [f.kind for f in facts] == ["forbidden", "required", "reserved", "preferred"]
    assert forbidden.confirmed and forbidden.teachers == ("P1",)
    assert required.confirmed is False
    assert required.start == date(2026, 3, 2)
    assert reserved.kind == "reserved"
    assert preferred.technological_only is True
    assert preferred.subjects == ("Matemática",)


def test_room_rules_without_audience_or_rooms_are_settings():
    rules = _read(
        room_rows=[
            {"id": "S1", "Força": "Preferida", "Sala(s)": ["Sala 1"]},
            {"id": "S2", "Força": "Preferida", "docentes": ["P1"], "Sala(s)": []},
        ]
    )
    assert rules.facts == ()
    assert rules.settings == (("S1", None), ("S2", None))


def test_preferred_room_rules_follow_nature_order():
    rules = _read(
        room_rows=[
            {
                "id": "S1",
                "Força": "Preferida",
                "Natureza": "Não prioritária",
                "turmas": ["10A"],
                "Sala(s)": ["Sala 1"],
            },
            {
                "id": "S2",
                "Força": "Preferida",
                "Natureza": "Secundária",
                "turmas": ["10A"],
                "Sala(s)": ["Sala 1"],
            },
            {
                "id": "S3",
                "Força": "Preferida",
                "Natureza": "Principal",
                "turmas": ["10A"],
                "Sala(s)": ["Sala 1"],
            },
            {
                "id": "S0",
                "Força": "Obrigatória",
                "Natureza": "Principal",
                "turmas": ["10A"],
                "Sala(s)": ["Sala 1"],
            },
        ]
    )
    assert [fact.kind for fact in rules.facts] == [
        "preferred",
        "preferred",
        "preferred",
        "required",
    ]
    assert [fact.id for fact in rules.facts if fact.kind == "preferred"] == ["S3", "S2", "S1"]
    assert rules.facts[-1].id == "S0"


# --- Part 2: API bodies ---

_IDS = {
    "teacher": {"P1": 1, "P2": 2},
    "class": {"10A": 10, "10B": 11},
    "subject": {"Matemática": 20, "Tecnologia": 21},
    "course": {"C1": 30},
    "room": {"Sala 1": 40, "Sala 2": 41},
    "building": {"Ed1": 50, "Sala 1": 51},
    "module": {("Matemática", "M1"): 60},
}


def _find(kind, name):
    try:
        return _IDS[kind][name]
    except KeyError:
        raise LookupError((kind, name)) from None


def _bodies_of(row, **kwargs):
    [fact] = _read([row], **kwargs).facts
    return rule_bodies(fact, _find)


def test_bodies_status_strength_whole_day_and_times():
    active = _bodies_of(_rule(id="R1", docente="P1"))[0]
    assert (active["kind"], active["strength"], active["status"]) == (
        "UNAVAILABLE",
        "HARD",
        "ACTIVE",
    )
    assert "start_time" not in active and "end_time" not in active
    assert _bodies_of(_rule(id="R1", ativa=False))[0]["status"] == "OFF"
    unconfirmed = rule_bodies(
        RuleFact(id="S1", kind="forbidden", active=True, confirmed=False, rooms=("Sala 1",)),
        _find,
    )[0]
    assert unconfirmed["status"] == "TO_CONFIRM"
    timed = _bodies_of(_rule(id="R1", **{"hora início": 510, "hora fim": 1440}))[0]
    assert (timed["start_time"], timed["end_time"]) == ("08:30:00", "23:59:00")


def test_bodies_unavailable_targets_and_dates_exclude_start_end_weekdays():
    [body] = _bodies_of(
        _rule(
            id="R1",
            docente=None,
            docentes=["P1"],
            turmas=["10A"],
            **{"exceto turmas": ["10B"], "local bloqueio": "Ed1"},
        ),
        room_rows=(),
    )
    assert body["targets"] == [
        {"kind": "teacher", "id": 1, "role": "INCLUDE"},
        {"kind": "class", "id": 10, "role": "INCLUDE"},
        {"kind": "class", "id": 11, "role": "EXCEPT"},
        {"kind": "building", "id": 50, "role": "INCLUDE"},
    ]
    dated = RuleFact(
        id="R1",
        kind="unavailable",
        active=True,
        start=date(2026, 3, 2),
        end=date(2026, 3, 6),
        dates=(date(2026, 3, 3),),
        weekdays=(0, 1),
        teachers=("P1",),
    )
    [body] = rule_bodies(dated, _find)
    assert body["dates"] == ["2026-03-03"]
    assert "starts_on" not in body and "ends_on" not in body and "weekdays" not in body
    assert dated.start is not None and dated.start.isoformat() == "2026-03-02"


def test_bodies_swap_has_params_and_building_target_without_when_fields():
    [body] = _bodies_of(
        _rule(
            id="R2",
            tipo="troca_disponibilidade",
            período=None,
            periodo="temporario",
            início="2026-03-02",
            fim="2026-03-03",
            **{"data origem": "2026-03-02", "data destino": "2026-03-03"},
            **{"local destino": "Ed1"},
        )
    )
    assert body["kind"] == "SWAP_DAY"
    assert body["params"] == {"from_date": "2026-03-02", "to_date": "2026-03-03"}
    assert body["targets"] == [
        {"kind": "teacher", "id": 1, "role": "INCLUDE"},
        {"kind": "building", "id": 50, "role": "INCLUDE"},
    ]
    for key in ("starts_on", "ends_on", "dates", "weekdays", "start_time", "end_time"):
        assert key not in body


def test_bodies_no_lessons_and_hold_with_module_target():
    [no_lessons] = _bodies_of(_rule(id="R1", tipo="disciplina", disciplina="Matemática"))
    assert no_lessons["kind"] == "NO_LESSONS"
    assert no_lessons["params"] == {}
    assert {"kind": "subject", "id": 20, "role": "INCLUDE"} in no_lessons["targets"]
    [hold] = _bodies_of(_rule(id="R2", tipo="disciplina", disciplina="Matemática", módulo="M1"))
    assert hold["kind"] == "NO_LESSONS"
    assert {"kind": "module", "id": 60, "role": "INCLUDE"} in hold["targets"]
    assert {"kind": "subject", "id": 20, "role": "INCLUDE"} in hold["targets"]


def test_bodies_hours_days_and_margin():
    [hours] = _bodies_of(
        _rule(
            id="R1",
            tipo="carga",
            modo="intervalo",
            tempos=10,
            proporcional=True,
            **{"tempos máximo": 14},
        )
    )
    assert hours["kind"] == "TEACHER_HOURS"
    assert hours["params"] == {"min_minutes": 600, "max_minutes": 840, "proportional": True}
    assert {"kind": "teacher", "id": 1, "role": "INCLUDE"} in hours["targets"]
    [min_only] = _bodies_of(_rule(id="R2", tipo="carga", modo="minimo", tempos=10))
    assert min_only["params"] == {"min_minutes": 600, "proportional": False}
    [days] = _bodies_of(_rule(id="R3", tipo="dias_letivos", tempos=4))
    assert (days["kind"], days["params"]) == ("TEACHER_DAYS", {"max_days": 4})
    [margin] = _bodies_of(_rule(id="R4", tipo="cargo", modo="geral", tempos=80))
    assert (margin["kind"], margin["params"]) == ("ROLE_MARGIN", {"margin_percent": 80})


def test_bodies_block_maximum_and_minimum_variants():
    [tech] = _bodies_of(_rule(id="R1", tipo="tecnologia", tempos=4))
    assert tech["kind"] == "BLOCK_EXCEPTION"
    assert tech["params"] == {
        "block_max": 4,
        "block_day_max": 4,
        "block_single_shift": False,
    }
    [two] = _bodies_of(_rule(id="R2", tipo="flexibilidade", **{"blocos de dois": True}))
    assert two["kind"] == "BLOCK_EXCEPTION"
    assert two["params"] == {"block_min": 2}


def test_bodies_window_one_body_per_weekday():
    grids = parse_grid_sheet(GRID_ROWS)
    cfg = {
        "regras_configuraveis": [
            _rule(
                id="R1",
                tipo="desporto",
                docente=None,
                local="Sala 1",
                **{"janelas semanais": {"segunda": [1, 2], "quarta": [5]}},
            )
        ]
    }
    [fact] = read_school_rules(cfg, SchoolChoices(), grids, SHIFT_BEFORE).facts
    bodies = rule_bodies(fact, _find)
    assert [body["kind"] for body in bodies] == ["SUBJECT_WINDOW", "SUBJECT_WINDOW"]
    assert (bodies[0]["weekdays"], bodies[0]["start_time"], bodies[0]["end_time"]) == (
        [0],
        "08:30:00",
        "10:20:00",
    )
    assert (bodies[1]["weekdays"], bodies[1]["start_time"], bodies[1]["end_time"]) == (
        [2],
        "13:30:00",
        "14:20:00",
    )
    assert {"kind": "building", "id": 51, "role": "INCLUDE"} in bodies[0]["targets"]
    assert "start_time" in bodies[0] and "dates" not in bodies[0]


def test_bodies_limit_room_rules_and_exception():
    [limit] = _bodies_of(_rule(id="R1", tipo="simultaneidade", tempos=2, disciplina="Matemática"))
    assert (limit["kind"], limit["params"]) == ("MAX_SIMULTANEOUS", {"max_teachers": 2})
    rows = [
        {
            "id": "S1",
            "Força": "Obrigatória",
            "turmas": ["10A"],
            "Sala(s)": ["Sala 1"],
            "componente": "Tecnológica",
        },
        {"id": "S2", "Força": "Proibida", "turmas": ["10A"], "Sala(s)": ["Sala 2"]},
        {"id": "S3", "Força": "Preferida", "turmas": ["10A"], "Sala(s)": ["Sala 1", "Sala 2"]},
        {
            "id": "S4",
            "Força": "Preferida",
            "Natureza": "Exclusiva",
            "turmas": ["10A"],
            "Sala(s)": ["Sala 1"],
        },
    ]
    bodies = {}
    for row in rows:
        [fact] = _read(room_rows=[row]).facts
        [body] = rule_bodies(fact, _find)
        bodies[body["kind"]] = body
    assert bodies["ROOM_REQUIRED"]["params"] == {"technological_only": True}
    assert bodies["ROOM_REQUIRED"]["targets"][-1] == {
        "kind": "room",
        "id": 40,
        "role": "INCLUDE",
    }
    assert bodies["ROOM_FORBIDDEN"]["params"] == {}
    preferred = bodies["ROOM_PREFERRED"]
    assert preferred["strength"] == "PREFERENCE"
    assert preferred["params"] == {"room_order": [40, 41]}
    assert bodies["ROOM_RESERVED"]["kind"] == "ROOM_RESERVED"
    exc = read_school_rules(
        {
            "regras_configuraveis": [
                _rule(
                    id="R1",
                    tipo="flexibilidade",
                    **{"salas alternativas": True, "sem computadores": True},
                )
            ]
        },
        SchoolChoices(),
        {},
        SHIFT_BEFORE,
    ).facts[0]
    [body] = rule_bodies(exc, _find)
    assert body["kind"] == "ROOM_EXCEPTION"
    assert body["params"] == {"other_rooms": True, "without_computers": True}
    only = RuleFact(id="R2", kind="exception", active=True, values={"without_computers": True})
    assert rule_bodies(only, _find)[0]["params"] == {"without_computers": True}


def test_bodies_fixed_inside_and_outside_activity():
    [inside] = _bodies_of(
        _rule(id="R1", tipo="janela", tempos=2, **{"hora início": 600, "hora fim": 660})
    )
    assert inside["kind"] == "FIXED_LESSON"
    assert inside["params"] == {"lessons": 2}
    assert (inside["start_time"], inside["end_time"]) == ("10:00:00", "11:00:00")
    assert not any(target["kind"] == "building" for target in inside["targets"])
    grids = parse_grid_sheet(GRID_ROWS)
    cfg = {
        "regras_configuraveis": [
            _rule(
                id="R2",
                tipo="desporto",
                local="Sala 1",
                **{"atividade exterior": True, "janelas semanais": {"segunda": [1, 2]}},
            )
        ]
    }
    [outside_fact] = read_school_rules(cfg, SchoolChoices(), grids, SHIFT_BEFORE).facts
    [outside] = rule_bodies(outside_fact, _find)
    assert outside["kind"] == "FIXED_LESSON"
    assert outside["params"] == {}
    assert outside["weekdays"] == [0]
    assert {"kind": "building", "id": 51, "role": "INCLUDE"} in outside["targets"]


def test_bodies_balance_and_priority_are_preferences():
    [balance] = _bodies_of(_rule(id="R1", tipo="equilibrio", tempos=3))
    assert balance["kind"] == "BALANCE_CLASSES"
    assert balance["strength"] == "PREFERENCE"
    assert balance["params"] == {"max_difference_minutes": 180}
    [priority] = _bodies_of(_rule(id="R2", tipo="prioridade", turmas=["10A", "10B"]))
    assert priority["kind"] == "PRIORITY_CLASSES"
    assert priority["strength"] == "PREFERENCE"
    assert priority["params"] == {}
    role = rule_bodies(
        RuleFact(id="R3", kind="margin", active=True, teachers=("P1",), values={"percent": 100}),
        _find,
    )[0]
    assert role["strength"] == "HARD"


# --- Part 3: check_rules ---

MON, TUE, WED, THU = date(2026, 3, 2), date(2026, 3, 3), date(2026, 3, 4), date(2026, 3, 5)
WEEK2_MON = date(2026, 3, 9)


def _fact(id="F1", kind="unavailable", **overrides):
    base = {"active": True, "confirmed": True}
    base.update(overrides)
    return RuleFact(id=id, kind=kind, **base)


def _block_lessons(day, count, *, prefix="L", teacher="P1", subject="Matemática", start=480):
    return [
        _lesson(
            f"{prefix}{i}",
            teacher=teacher,
            subject=subject,
            day=day,
            start=start + 60 * i,
            end=start + 60 * (i + 1),
        )
        for i in range(count)
    ]


def test_check_rules_only_active_confirmed_and_in_force_on_the_day():
    fact = _fact(
        kind="unavailable",
        teachers=("P1",),
        start_min=500,
        end_min=600,
        start=TUE,
        weekdays=(1,),
    )
    lessons = [_lesson(day=MON, start=510, end=560)]
    assert "F1" not in check_rules(lessons, [_fact(active=False, teachers=("P1",))], CheckContext())
    assert "F1" not in check_rules(
        lessons, [_fact(confirmed=False, teachers=("P1",))], CheckContext()
    )
    assert check_rules(lessons, [fact], CheckContext())["F1"][0]["violations"] == 0
    dated = _fact(kind="unavailable", teachers=("P1",), dates=(TUE,), start_min=500, end_min=600)
    assert (
        check_rules([_lesson(day=TUE, start=510, end=560)], [dated], CheckContext())["F1"][0][
            "violations"
        ]
        == 1
    )
    weekday = _fact(kind="unavailable", teachers=("P1",), weekdays=(0,), start_min=500, end_min=600)
    assert (
        check_rules([_lesson(day=MON, start=510, end=560)], [weekday], CheckContext())["F1"][0][
            "violations"
        ]
        == 1
    )


def test_unavailable_and_no_lessons_audience_hours_and_joint_class():
    closed = _fact(
        id="U1", kind="unavailable", teachers=("P1",), building="Ed1", start_min=500, end_min=600
    )
    in_room = _lesson(teacher="P1", building="Ed1", start=510, end=560)
    outside = _lesson(key="L2", teacher="P1", building="Ed1", start=600, end=650)
    other = _lesson(key="L3", teacher="P2", building="Ed1", start=510, end=560)
    result = check_rules([in_room, outside, other], [closed], CheckContext())["U1"][0]
    assert (result["reached"], result["violations"]) == (2, 1)
    joint_rule = _fact(id="U2", kind="unavailable", classes=("10B",), start_min=0, end_min=1440)
    joint = _lesson(classes=("10A", "10B"))
    assert check_rules([joint], [joint_rule], CheckContext())["U2"][0]["violations"] == 1
    excepted = _fact(id="U3", kind="unavailable", classes=("10B",), except_classes=("10B",))
    assert check_rules([joint], [excepted], CheckContext())["U3"][0]["violations"] == 0
    no_math = _fact(
        id="N1", kind="no_lessons", subjects=("Matemática",), start_min=510, end_min=560
    )
    math = _lesson(subject="Matemática", start=510, end=560)
    history = _lesson(key="L9", subject="História", start=510, end=560)
    result = check_rules([math, history], [no_math], CheckContext())["N1"][0]
    assert (result["reached"], result["violations"]) == (1, 1)


def test_swap_teacher_on_origin_date_is_a_violation():
    fact = _fact(
        kind="swap",
        teachers=("P1",),
        values={"from_date": MON, "to_date": TUE},
    )
    assert check_rules([_lesson(day=MON)], [fact], CheckContext())["F1"][0]["violations"] == 1
    assert check_rules([_lesson(day=TUE)], [fact], CheckContext())["F1"][0]["violations"] == 0


def test_hold_a_lesson_with_that_module():
    fact = _fact(kind="hold", subjects=("Matemática",), values={"module": "M1"})
    with_module = _lesson(modules=("M1",))
    other_module = _lesson(key="L2", modules=("M2",))
    result = check_rules([with_module, other_module], [fact], CheckContext())["F1"][0]
    assert (result["reached"], result["violations"]) == (2, 1)
    assert with_module.key in result["samples"][0]


def test_window_inside_and_outside_hours_and_building():
    fact = _fact(
        kind="window",
        subjects=("Matemática",),
        classes=("10A",),
        building="Ed1",
        values={"hours": ((0, 510, 620),)},
    )
    inside = _lesson(building="Ed1", start=510, end=560)
    late = _lesson(key="L2", building="Ed1", day=MON, start=600, end=650)
    tuesday = _lesson(key="L3", building="Ed1", day=TUE, start=510, end=560)
    other_building = _lesson(key="L4", building="Ed2", start=510, end=560)
    result = check_rules([inside, late, tuesday, other_building], [fact], CheckContext())["F1"][0]
    assert (result["reached"], result["violations"]) == (3, 2)


def test_windows_of_one_lesson_add_up_and_an_outside_activity_opens_its_hours():
    common = {"subjects": ("Matemática",), "classes": ("10A",)}
    monday = _fact("F1", "window", values={"hours": ((0, 510, 620),)}, **common)
    tuesday = _fact("F2", "window", values={"hours": ((1, 510, 620),)}, **common)
    outside = _fact(
        "F3",
        "fixed",
        values={"outside": True},
        building="Campo",
        weekdays=(2,),
        start_min=510,
        end_min=620,
        **common,
    )
    lessons = [_lesson(day=MON), _lesson("L2", day=TUE), _lesson("L3", day=WED)]
    alone = check_rules(lessons, [monday], CheckContext())["F1"][0]
    assert alone["violations"] == 2
    together = check_rules(lessons, [monday, tuesday, outside], CheckContext())
    assert [together[key][0]["violations"] for key in ("F1", "F2")] == [0, 0]
    late = check_rules([_lesson(day=WED, start=700, end=760)], [monday, outside], CheckContext())
    assert late["F1"][0]["violations"] == 1


def test_read_names_a_repeated_teacher_and_subject_once():
    row = _rule(docentes=["P1", "P2"], disciplinas=["Matemática"], disciplina="Matemática")
    facts = _read([row]).facts
    assert {fact.teachers for fact in facts} == {("P1", "P2")}
    assert {fact.subjects for fact in facts} == {("Matemática",)}


def test_hours_over_high_short_week_and_distinct_lessons():
    fact = _fact(
        kind="hours",
        teachers=("P1",),
        values={"low": 600, "high": 720, "proportional": False},
    )
    full = _block_lessons(MON, 12)
    duplicate = _lesson("DUP", day=MON, start=480, end=540)
    pass_result = check_rules([*full, duplicate], [fact], CheckContext())["F1"][0]
    assert (pass_result["violations"], pass_result["short_weeks"]) == (0, 0)
    over = check_rules(
        [*full, _lesson("L13", day=MON, start=1200, end=1260)], [fact], CheckContext()
    )
    assert (over["F1"][0]["violations"], over["F1"][0]["short_weeks"]) == (1, 0)
    short = check_rules(_block_lessons(MON, 9), [fact], CheckContext())["F1"][0]
    assert (short["violations"], short["short_weeks"]) == (0, 1)


def test_hours_proportional_rounding_to_whole_hours():
    fact = _fact(
        id="F1",
        kind="hours",
        teachers=("P1",),
        values={"low": 600, "high": 720, "proportional": True},
    )
    week_600 = (
        _block_lessons(MON, 3, prefix="A")
        + _block_lessons(TUE, 2, prefix="B")
        + _block_lessons(WED, 3, prefix="C")
        + _block_lessons(THU, 2, prefix="D")
    )
    week_660 = (
        _block_lessons(MON, 4, prefix="A")
        + _block_lessons(TUE, 2, prefix="B")
        + _block_lessons(WED, 3, prefix="C")
        + _block_lessons(THU, 2, prefix="D")
    )
    assert check_rules(week_600, [fact], CheckContext())["F1"][0]["violations"] == 0
    assert check_rules(week_660, [fact], CheckContext())["F1"][0]["violations"] == 1
    two_days = _fact(
        id="F2",
        kind="hours",
        teachers=("P1",),
        values={"low": 60, "high": 720, "proportional": True},
    )
    week2_300 = _block_lessons(WEEK2_MON, 3, prefix="E") + _block_lessons(
        WEEK2_MON + timedelta(days=1), 2, prefix="F"
    )
    assert check_rules(week2_300, [two_days], CheckContext())["F2"][0]["violations"] == 0
    week2_360 = _block_lessons(WEEK2_MON, 4, prefix="E") + _block_lessons(
        WEEK2_MON + timedelta(days=1), 2, prefix="F"
    )
    assert check_rules(week2_360, [two_days], CheckContext())["F2"][0]["violations"] == 1


def test_days_teaching_days_per_week_over_max():
    fact = _fact(kind="days", teachers=("P1",), values={"max_days": 2})
    two_days = _block_lessons(MON, 2) + _block_lessons(TUE, 1)
    assert check_rules(two_days, [fact], CheckContext())["F1"][0]["violations"] == 0
    three_days = two_days + _block_lessons(WED, 1)
    result = check_rules(three_days, [fact], CheckContext())["F1"][0]
    assert (result["violations"], result["reached"]) == (1, 1)


def test_limit_peak_simultaneous_and_joint_lesson_counts_once():
    fact = _fact(kind="limit", subjects=("Matemática",), values={"maximum": 1})
    joint = _lesson(classes=("10A", "10B"), day=MON, start=510, end=560)
    assert check_rules([joint], [fact], CheckContext())["F1"][0]["violations"] == 0
    overlapping = [
        _lesson("A", teacher="P1", day=MON, start=510, end=560),
        _lesson("B", teacher="P2", day=MON, start=540, end=590),
    ]
    assert check_rules(overlapping, [fact], CheckContext())["F1"][0]["violations"] == 1
    beside = [
        _lesson("A", teacher="P1", day=MON, start=510, end=560),
        _lesson("B", teacher="P2", day=MON, start=560, end=610),
    ]
    assert check_rules(beside, [fact], CheckContext())["F1"][0]["violations"] == 0


def test_forbidden_room_violation_and_other_room():
    fact = _fact(kind="forbidden", classes=("10A",), rooms=("Sala 2",))
    forbidden_lesson = _lesson(room="Sala 2")
    allowed = _lesson(key="L2", room="Sala 1")
    result = check_rules([forbidden_lesson, allowed], [fact], CheckContext())["F1"][0]
    assert (result["reached"], result["violations"]) == (2, 1)


def test_reserved_room_violation_when_no_reserved_rule_reaches():
    fact = _fact(id="R1", kind="reserved", teachers=("P1",), rooms=("Sala 1",))
    p1_lesson = _lesson(teacher="P1", room="Sala 1")
    p2_lesson = _lesson(key="L2", teacher="P2", room="Sala 1")
    other_room = _lesson(key="L3", teacher="P2", room="Sala 2")
    result = check_rules([p1_lesson, p2_lesson, other_room], [fact], CheckContext())["R1"][0]
    assert (result["reached"], result["violations"]) == (2, 1)
    second = _fact(id="R2", kind="reserved", teachers=("P2",), rooms=("Sala 1",))
    result = check_rules([p1_lesson, p2_lesson], [fact, second], CheckContext())["R1"][0]
    assert result["violations"] == 0


def test_required_room_precedence_union_and_exception():
    class_rule = _fact(id="C1", kind="required", classes=("10A",), rooms=("Sala 1",))
    teacher_rule = _fact(id="T1", kind="required", teachers=("P1",), rooms=("Sala 2",))
    lesson = _lesson(teacher="P1", classes=("10A",), room="Sala 1")
    results = check_rules([lesson], [class_rule, teacher_rule], CheckContext())
    assert results["C1"][0]["violations"] == 0 and results["T1"][0]["violations"] == 0
    wrong = _lesson(teacher="P1", classes=("10A",), room="Sala 2")
    results = check_rules([wrong], [class_rule, teacher_rule], CheckContext())
    assert results["C1"][0]["violations"] == 1
    assert results["T1"][0]["violations"] == 0
    exception = _fact(id="E1", kind="exception", classes=("10A",), values={"other_rooms": True})
    results = check_rules([wrong], [class_rule, teacher_rule, exception], CheckContext())
    assert results["C1"][0]["violations"] == 0 and results["T1"][0]["violations"] == 0
    first = _fact(id="R1", kind="required", teachers=("P2",), rooms=("Sala 1",))
    second = _fact(id="R2", kind="required", teachers=("P2",), rooms=("Sala 2",))
    union_lesson = _lesson(key="L9", teacher="P2", classes=("10B",), room="Sala 2")
    results = check_rules([union_lesson], [first, second], CheckContext())
    assert results["R1"][0]["violations"] == 0 and results["R2"][0]["violations"] == 0


def test_computers_rule_and_without_computers_exception():
    context = CheckContext(
        computer_subjects=("Informática",),
        room_computers={"Sala 1": 10, "Sala 2": 0},
    )
    without = _lesson(key="A", subject="Informática", room="Sala 2")
    with_computers = _lesson(key="B", subject="Informática", room="Sala 1")
    assert check_rules([without], [], context)["COMPUTERS"][0]["violations"] == 1
    assert check_rules([with_computers], [], context)["COMPUTERS"][0]["violations"] == 0
    other_rooms = _fact(kind="exception", classes=("10A",), values={"other_rooms": True})
    assert check_rules([without], [other_rooms], context)["COMPUTERS"][0]["violations"] == 1
    exempt = _fact(kind="exception", classes=("10A",), values={"without_computers": True})
    assert check_rules([without], [exempt], context)["COMPUTERS"][0]["violations"] == 0


def test_preferred_never_violates_and_counts_lessons_inside():
    fact = _fact(kind="preferred", classes=("10A",), rooms=("Sala 1", "Sala 2"))
    inside_one = _lesson("A", room="Sala 1")
    inside_two = _lesson("B", room="Sala 2")
    outside = _lesson("C", room="Sala 3")
    result = check_rules([inside_one, inside_two, outside], [fact], CheckContext())["F1"][0]
    assert (result["reached"], result["inside"], result["violations"]) == (3, 2, 0)
    assert result["samples"] == []


def test_fixed_missing_lessons_reported_apart_per_school_day():
    fact = _fact(
        id="F1",
        kind="fixed",
        teachers=("P1",),
        classes=("10A",),
        subjects=("Matemática",),
        start_min=510,
        end_min=620,
        end=WED,
        values={"asked": 2, "outside": False},
    )
    monday = [
        _lesson("A", day=MON, start=510, end=560),
        _lesson("B", day=MON, start=560, end=620),
    ]
    tuesday = [
        _lesson("C", day=TUE, start=510, end=560),
        _lesson("D", day=TUE, start=510, end=560, subject="História"),
        _lesson("E", day=TUE, start=480, end=540),
    ]
    result = check_rules([*monday, *tuesday], [fact], CheckContext())["F1"][0]
    assert result["violations"] == 0
    assert result["missing"] == 1
    assert result["reached"] == 2
    assert any("2026-03-03" in sample for sample in result["samples"])


def test_reported_only_checks_count_reached_without_violations():
    cases = [
        _fact(id="B1", kind="block", teachers=("P1",), values={"maximum": 4}),
        _fact(id="M1", kind="margin", teachers=("P1",), values={"percent": 80}),
        _fact(id="E1", kind="balance", teachers=("P1",), values={"maximum_hours": 3}),
        _fact(id="P1", kind="priority", teachers=("P1",), classes=("10A",)),
        _fact(id="X1", kind="exception", classes=("10A",), values={"other_rooms": True}),
    ]
    results = check_rules([_lesson()], cases, CheckContext())
    for fact in cases:
        assert results[fact.id][0]["violations"] == 0
        assert results[fact.id][0]["reached"] == 1
        assert results[fact.id][0]["samples"] == []


def test_samples_are_capped_at_five_but_violations_count_all():
    fact = _fact(kind="forbidden", classes=("10A",), rooms=("Sala 2",))
    lessons = [_lesson(f"L{i}", room="Sala 2") for i in range(7)]
    result = check_rules(lessons, [fact], CheckContext())["F1"][0]
    assert result["violations"] == 7
    assert len(result["samples"]) == 5


# --- Part 4: blocks, class hours, groups and gaps ---

PERIODS = {
    1: (510, 560),
    2: (570, 620),
    3: (630, 680),
    4: (690, 740),
    5: (810, 860),
    6: (870, 920),
    7: (930, 980),
}


def _period_lesson(
    key,
    period,
    *,
    day=MON,
    assignment_id=1,
    classes=("10A",),
    teacher="P1",
    subject="Tecnologia",
    room="Sala 1",
):
    start, end = PERIODS[period]
    return _lesson(
        key,
        assignment_id=assignment_id,
        classes=classes,
        teacher=teacher,
        subject=subject,
        room=room,
        building="Sala 1",
        day=day,
        start=start,
        end=end,
    )


def _class_lesson(key, day, start, end, classes=("10A",), subject="Matemática"):
    return _lesson(
        key,
        classes=classes,
        day=day,
        start=start,
        end=end,
        subject=subject,
        room="Sala 1",
        building="Sala 1",
    )


def _tech_context():
    return CheckContext(technological_subjects=("Tecnologia",))


def test_check_blocks_runs_of_consecutive_periods_and_per_day_maximum():
    grids = parse_grid_sheet(GRID_ROWS)
    context = _tech_context()
    single = check_blocks([_period_lesson("A", 1)], [], grids, SchoolChoices(), context)["blocks"]
    assert (single["reached"], single["violations"], single["single_runs"]) == (1, 0, 1)
    five = [_period_lesson(f"L{i}", i) for i in range(1, 6)]
    result = check_blocks(five, [], grids, SchoolChoices(), context)["blocks"]
    assert (result["violations"], result["long_runs"], result["over_day"]) == (1, 1, 1)
    two_runs = [_period_lesson(f"R{i}", i) for i in (1, 2, 3, 5, 6)]
    result = check_blocks(two_runs, [], grids, SchoolChoices(), context)["blocks"]
    assert (result["violations"], result["long_runs"], result["over_day"]) == (1, 0, 1)


def test_check_blocks_exception_maximum_relaxes_or_tightens_the_rule():
    grids = parse_grid_sheet(GRID_ROWS)
    context = _tech_context()
    five = [_period_lesson(f"L{i}", i) for i in range(1, 6)]
    relaxed = _fact(
        id="B1", kind="block", teachers=("P1",), values={"maximum": 5, "both_shifts": True}
    )
    result = check_blocks(five, [relaxed], grids, SchoolChoices(), context)["blocks"]
    assert result["violations"] == 0
    tighter = _fact(id="B2", kind="block", teachers=("P1",), values={"maximum": 3})
    result = check_blocks(five[:4], [tighter], grids, SchoolChoices(), context)["blocks"]
    assert result["violations"] == 1


def test_check_blocks_lunch_split_and_both_shifts_exception():
    grids = parse_grid_sheet(GRID_ROWS)
    context = _tech_context()
    choices = SchoolChoices(lunch_turns={"Sala 1": ((750, 780),)})
    split = [_period_lesson("A", 4), _period_lesson("B", 6)]
    result = check_blocks(split, [], grids, choices, context)["blocks"]
    assert (result["violations"], result["lunch_splits"], result["single_runs"]) == (1, 1, 2)
    ok = [_period_lesson("A", 1), _period_lesson("B", 2)]
    assert check_blocks(ok, [], grids, choices, context)["blocks"]["violations"] == 0
    relaxed = _fact(id="B1", kind="block", teachers=("P1",), values={"both_shifts": True})
    assert check_blocks(split, [relaxed], grids, choices, context)["blocks"]["violations"] == 0


def test_check_blocks_concentrated_subjects_overlapping_ranges():
    grids = parse_grid_sheet(GRID_ROWS)
    choices = SchoolChoices(concentrated_subjects=("Matemática",))
    first = [_period_lesson("A1", 1, assignment_id=1, subject="Matemática")]
    same_day = [_period_lesson("A2", 2, classes=("10B",), subject="Matemática")]
    result = check_blocks(first + same_day, [], grids, choices, CheckContext())
    assert (result["concentrated"]["reached"], result["concentrated"]["violations"]) == (2, 0)
    other_day = [_period_lesson("A2", 2, day=WED, classes=("10B",), subject="Matemática")]
    result = check_blocks(first + other_day, [], grids, choices, CheckContext())
    assert result["concentrated"]["violations"] == 0
    history = [
        _period_lesson("H1", 1, assignment_id=1, subject="História"),
        _period_lesson("H2", 2, assignment_id=2, subject="História"),
    ]
    result = check_blocks(history, [], grids, choices, CheckContext())
    assert result["concentrated"]["reached"] == 0


def test_concentrated_classes_taught_together_are_one_unit():
    grids = parse_grid_sheet(GRID_ROWS)
    choices = SchoolChoices(concentrated_subjects=("Matemática",))

    def check(*rows):
        lessons = [
            _period_lesson(f"L{i}", period, day=day, classes=classes, subject="Matemática")
            for i, (classes, day, period) in enumerate(rows)
        ]
        return check_blocks(lessons, [], grids, choices, CheckContext())["concentrated"]

    one, two, both = ("10A",), ("10B",), ("10A", "10B")
    joint = check((both, MON, 1), (both, TUE, 1))
    assert (joint["reached"], joint["violations"], joint["split_classes"]) == (1, 0, 0)
    crossed = check((one, MON, 1), (("10B", "10C"), TUE, 1), (one, WED, 1))
    assert (crossed["reached"], crossed["violations"]) == (2, 1)
    split = check((one, MON, 1), (both, TUE, 1))
    assert (split["violations"], split["split_classes"]) == (0, 1)
    assert check((one, MON, 1), (two, MON, 2))["violations"] == 0
    assert check((both, MON, 1), (two, TUE, 1), (both, WED, 1))["violations"] == 1


def test_bodies_window_keeps_its_dates():
    values = {"hours": ((0, 510, 620),)}
    fact = _fact(kind="window", subjects=("Matemática",), start=MON, end=WED, values=values)
    [body] = rule_bodies(fact, lambda kind, name: 1)
    assert (body["starts_on"], body["ends_on"]) == (MON.isoformat(), WED.isoformat())
    with pytest.raises(ValueError, match="single dates"):
        rule_bodies(_fact(kind="window", dates=(MON,), values=values), lambda kind, name: 1)


def test_swap_empties_the_first_day_in_every_building():
    fact = _fact(
        kind="swap",
        teachers=("P1",),
        building="Ed1",
        values={"from_date": MON, "to_date": TUE},
    )
    result = check_rules([_lesson(day=MON, building="Ed2")], [fact], CheckContext())
    assert result["F1"][0]["violations"] == 1


def test_read_refuses_a_repetition_it_cannot_check():
    with pytest.raises(ValueError, match="repetition"):
        _read([_rule(**{"repetição": "quinzenal"})])


def test_check_class_hours_day_and_week_limits():
    choices = SchoolChoices(max_day_minutes=120, max_week_minutes=300)
    monday = [_class_lesson("A", MON, 480, 540), _class_lesson("B", MON, 540, 600)]
    tuesday = [_class_lesson("C", TUE, 480, 540), _class_lesson("D", TUE, 540, 600)]
    result = check_class_hours(monday + tuesday, choices)
    assert (result["violations"], result["day_over"], result["week_over"]) == (0, 0, 0)
    heavy_monday = [*monday, _class_lesson("E", MON, 600, 660)]
    result = check_class_hours(
        [*heavy_monday, *tuesday, _class_lesson("F", WED, 480, 540)], choices
    )
    assert (result["day_over"], result["week_over"], result["violations"]) == (1, 1, 2)


def test_check_class_hours_free_lunch_turns_and_window():
    turns = SchoolChoices(lunch_turns={"Sala 1": ((750, 780), (810, 840))})
    assert check_class_hours([_class_lesson("A", MON, 740, 850)], turns)["no_free_lunch"] == 1
    assert check_class_hours([_class_lesson("B", TUE, 740, 760)], turns)["no_free_lunch"] == 0
    window = SchoolChoices(lunch_window=(750, 870), lunch_minutes=60)
    assert check_class_hours([_class_lesson("C", MON, 480, 540)], window)["no_free_lunch"] == 0
    broken = [_class_lesson("D", MON, 740, 800), _class_lesson("E", MON, 810, 880)]
    assert check_class_hours(broken, window)["no_free_lunch"] == 1


def test_check_groups_busy_teacher_room_classes_and_linked_exception():
    group = GroupFact(
        id="G1",
        teacher="P1",
        room="Sala 1",
        subject="Matemática",
        week_minutes=50,
        members=(("10A", True), ("10B", False)),
    )
    hour = GroupHour("G1", "P1", "Sala 1", MON, 510, 560)
    passing = [
        _period_lesson("A", 1, teacher="P2", classes=("10A",), subject="Matemática", room="Sala 2"),
        _period_lesson("B", 2, teacher="P1", classes=("10C",), subject="História"),
        _period_lesson("C", 3, teacher="P3", classes=("10B",), subject="História"),
    ]
    result = check_groups([group], [hour], passing)["G1"]
    assert (result["reached"], result["violations"]) == (1, 0)
    assert result["week_minutes"] == {"2026-W10": 50}
    blocked = [_period_lesson("D", 1, teacher="P1", classes=("10A", "10B"), subject="História")]
    result = check_groups([group], [hour], blocked)["G1"]
    assert result["violations"] == 4


def test_class_gap_hours_between_first_last_lunch_and_group_hour():
    grids = parse_grid_sheet(GRID_ROWS)
    choices = SchoolChoices()
    one_gap = [
        _period_lesson("A", 1, subject="Matemática"),
        _period_lesson("B", 3, subject="Matemática"),
    ]
    assert class_gap_hours(one_gap, grids, choices) == {
        "hours": 1,
        "days_with_two_or_more": 0,
    }
    two_gaps = [
        _period_lesson("C", 1, subject="Matemática"),
        _period_lesson("D", 4, subject="Matemática"),
    ]
    assert class_gap_hours(two_gaps, grids, choices) == {
        "hours": 2,
        "days_with_two_or_more": 1,
    }
    filled = [*two_gaps, _period_lesson("E", 2, subject="Matemática", assignment_id=3)]
    assert class_gap_hours(filled, grids, choices) == {
        "hours": 1,
        "days_with_two_or_more": 0,
    }
    group = GroupFact(
        id="G1",
        teacher="P1",
        room="Sala 1",
        subject="PLNM",
        week_minutes=60,
        members=(("10A", False),),
    )
    group_hour = GroupHour("G1", "P1", "Sala 1", MON, 570, 620)
    assert class_gap_hours(two_gaps, grids, choices, groups=[group], group_hours=[group_hour]) == {
        "hours": 1,
        "days_with_two_or_more": 0,
    }
    lunch_choices = SchoolChoices(lunch_window=(750, 800))
    across_lunch = [
        _period_lesson("F", 1, subject="Matemática"),
        _period_lesson("G", 5, subject="Matemática", assignment_id=2),
    ]
    assert class_gap_hours(across_lunch, grids, lunch_choices) == {
        "hours": 2,
        "days_with_two_or_more": 1,
    }


# --- Part 5: S26c corrections to the independent checker ---


def test_check_rules_keeps_one_result_per_fact_and_computers_is_a_list():
    hours = _fact(id="F1", kind="hours", teachers=("P1",), values={"low": 60, "high": 720})
    days = _fact(id="F1", kind="days", teachers=("P1",), values={"max_days": 1})
    results = check_rules([_lesson()], [hours, days], CheckContext())
    assert [result["kind"] for result in results["F1"]] == ["hours", "days"]
    assert [result["kind"] for result in results["COMPUTERS"]] == ["computers"]


def test_required_and_reserved_keep_each_fact_with_the_same_id():
    required_one = _fact(id="R1", kind="required", teachers=("P1",), rooms=("Sala 1",))
    required_two = _fact(id="R1", kind="required", teachers=("P1",), rooms=("Sala 2",))
    lesson = _lesson(teacher="P1", room="Sala 3")
    results = check_rules([lesson], [required_one, required_two], CheckContext())
    assert [result["violations"] for result in results["R1"]] == [1, 1]
    reserved_one = _fact(id="X1", kind="reserved", teachers=("P1",), rooms=("Sala 1",))
    reserved_two = _fact(id="X1", kind="reserved", teachers=("P2",), rooms=("Sala 2",))
    first = _lesson("A", teacher="P2", room="Sala 1")
    second = _lesson("B", teacher="P1", room="Sala 2")
    results = check_rules([first, second], [reserved_one, reserved_two], CheckContext())
    assert [(r["reached"], r["violations"]) for r in results["X1"]] == [(1, 1), (1, 1)]


def test_hours_week_with_school_days_and_no_lessons_is_short():
    fact = _fact(
        kind="hours", teachers=("P1",), values={"low": 600, "high": 720, "proportional": False}
    )
    other_teacher = _lesson(teacher="P2", day=MON, start=480, end=540)
    result = check_rules([other_teacher], [fact], CheckContext())["F1"][0]
    assert (result["short_weeks"], result["violations"]) == (1, 0)


def test_hours_low_uses_proportional_share_and_week_is_never_both():
    fact = _fact(
        kind="hours", teachers=("P1",), values={"low": 600, "high": 720, "proportional": True}
    )
    two_days = _block_lessons(MON, 2) + _block_lessons(TUE, 2)
    result = check_rules(two_days, [fact], CheckContext())["F1"][0]
    assert (result["short_weeks"], result["violations"]) == (0, 0)
    both = _fact(
        kind="hours", teachers=("P1",), values={"low": 600, "high": 240, "proportional": False}
    )
    result = check_rules(_block_lessons(MON, 6), [both], CheckContext())["F1"][0]
    assert (result["short_weeks"], result["violations"]) == (1, 0)


def test_class_gap_hours_group_hour_extends_day_and_only_member_classes():
    grids = parse_grid_sheet(GRID_ROWS)
    choices = SchoolChoices()
    group = GroupFact(
        id="G1",
        teacher="P1",
        room="Sala 1",
        subject="PLNM",
        week_minutes=60,
        members=(("10A", False),),
    )
    group_hour = GroupHour("G1", "P1", "Sala 1", MON, 810, 860)
    lessons = [
        _period_lesson("A", 1, classes=("10A", "10B"), subject="Matemática"),
        _period_lesson("B", 2, classes=("10A", "10B"), subject="Matemática", assignment_id=2),
    ]
    result_a = class_gap_hours(
        lessons, grids, choices, groups=[group], group_hours=[group_hour], classes=["10A"]
    )
    assert result_a == {"hours": 2, "days_with_two_or_more": 1}
    result_b = class_gap_hours(
        lessons, grids, choices, groups=[group], group_hours=[group_hour], classes=["10B"]
    )
    assert result_b == {"hours": 0, "days_with_two_or_more": 0}


def test_class_gap_hours_lunch_side_uses_lessons_and_group_hours_union():
    grids = parse_grid_sheet(GRID_ROWS)
    choices = SchoolChoices(lunch_window=(560, 620))
    group = GroupFact(
        id="G1",
        teacher="P1",
        room="Sala 1",
        subject="PLNM",
        week_minutes=50,
        members=(("10A", False),),
    )
    group_hour = GroupHour("G1", "P1", "Sala 1", MON, 510, 560)
    lessons = [
        _period_lesson("A", 3, subject="Matemática"),
        _period_lesson("B", 4, subject="Matemática", assignment_id=2),
    ]
    result = class_gap_hours(
        lessons, grids, choices, groups=[group], group_hours=[group_hour], classes=["10A"]
    )
    assert result == {"hours": 0, "days_with_two_or_more": 0}


def test_check_class_hours_counts_a_group_hour_during_a_class_lesson_once():
    group = GroupFact("G1", "P1", "Sala 1", "PLNM", 60, (("10A", True),))
    lessons = [_class_lesson("10A", MON, 480, 900)]

    def over(start: int, end: int) -> int:
        hour = GroupHour("G1", "P1", "Sala 1", MON, start, end)
        return check_class_hours(lessons, SchoolChoices(max_day_minutes=420), [group], [hour])[
            "group_day_over"
        ]

    assert over(480, 540) == 0
    assert over(870, 930) == 1
    assert over(900, 960) == 1


def test_check_class_hours_group_hours_apply_only_to_member_classes():
    choices = SchoolChoices(max_day_minutes=120, max_week_minutes=10000)
    lessons = [
        _class_lesson("A", MON, 480, 540, classes=("10A",)),
        _class_lesson("B", MON, 540, 600, classes=("10A",)),
        _class_lesson("C", MON, 480, 540, classes=("10B",)),
    ]
    group = GroupFact(
        id="G1",
        teacher="P9",
        room="Sala 2",
        subject="PLNM",
        week_minutes=60,
        members=(("10A", False),),
    )
    hour = GroupHour("G1", "P9", "Sala 2", MON, 600, 660)
    result = check_class_hours(lessons, choices, groups=[group], group_hours=[hour])
    assert (result["day_over"], result["violations"], result["group_day_over"]) == (0, 0, 1)


def test_check_blocks_and_class_gap_hours_raise_for_building_without_grid():
    grids = parse_grid_sheet(GRID_ROWS)
    lesson = _lesson("A", subject="Tecnologia", building="SemGrelha", day=MON, start=510, end=560)
    with pytest.raises(ValueError, match="SemGrelha"):
        check_blocks([lesson], [], grids, SchoolChoices(), _tech_context())
    with pytest.raises(ValueError, match="SemGrelha"):
        class_gap_hours([lesson], grids, SchoolChoices())


def test_check_blocks_and_class_gap_hours_raise_for_lesson_outside_grid():
    grids = parse_grid_sheet(GRID_ROWS)
    lesson = _lesson("A", subject="Tecnologia", building="Sala 1", day=MON, start=1400, end=1440)
    with pytest.raises(ValueError, match="grid"):
        check_blocks([lesson], [], grids, SchoolChoices(), _tech_context())
    with pytest.raises(ValueError, match="grid"):
        class_gap_hours([lesson], grids, SchoolChoices())


def test_rule_fact_without_checker_raises():
    with pytest.raises(ValueError, match="mystery"):
        check_rules([_lesson()], [_fact(kind="mystery")], CheckContext())


@pytest.mark.parametrize("kind", ["forbidden", "reserved", "required", "preferred"])
def test_room_rule_without_rooms_raises(kind):
    fact = _fact(id="R1", kind=kind, classes=("10A",), rooms=())
    with pytest.raises(ValueError, match="rooms"):
        check_rules([_lesson()], [fact], CheckContext())


def test_course_rule_with_class_without_course_raises():
    fact = _fact(kind="forbidden", classes=("10A",), courses=("C1",), rooms=("Sala 2",))
    with pytest.raises(ValueError, match="10A"):
        check_rules([_lesson()], [fact], CheckContext())
    known = CheckContext(course_of_class={"10A": "C1"})
    result = check_rules([_lesson(room="Sala 2")], [fact], known)["F1"][0]
    assert result["violations"] == 1


def test_rule_that_needs_a_subject_without_one_raises():
    fact = _fact(kind="no_lessons", teachers=("P1",), start_min=500, end_min=600)
    with pytest.raises(ValueError, match="subject"):
        check_rules([_lesson()], [fact], CheckContext())


def test_technological_rule_without_technological_subjects_raises():
    fact = _fact(
        kind="forbidden",
        classes=("10A",),
        rooms=("Sala 2",),
        technological_only=True,
    )
    with pytest.raises(ValueError, match="technological"):
        check_rules([_lesson()], [fact], CheckContext())


def test_swap_without_origin_date_raises():
    fact = _fact(kind="swap", teachers=("P1",), values={"to_date": TUE})
    with pytest.raises(ValueError, match="date"):
        check_rules([_lesson()], [fact], CheckContext())


def test_group_hour_for_unknown_group_raises():
    groups = [
        GroupFact(
            id="G1",
            teacher="P1",
            room="Sala 1",
            subject="PLNM",
            week_minutes=60,
            members=(("10A", False),),
        )
    ]
    hour = GroupHour("G2", "P1", "Sala 1", MON, 570, 620)
    with pytest.raises(ValueError, match="G2"):
        check_class_hours([_class_lesson("A", MON, 480, 540)], SchoolChoices(), groups, [hour])
    with pytest.raises(ValueError, match="G2"):
        check_groups(groups, [hour], [])


def test_module_source_imports_nothing_from_app():
    source_path = Path(__file__).resolve().parents[2] / "scripts" / "school_acceptance_phase4.py"
    tree = ast.parse(source_path.read_text(encoding="utf-8"))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)
    assert imported
    assert not [name for name in imported if name == "app" or name.startswith("app.")]
