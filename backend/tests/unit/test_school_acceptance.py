from __future__ import annotations

import csv
import io
import json
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

import openpyxl
import pytest

import scripts.school_acceptance as school_acceptance
from scripts.school_acceptance import (
    PHASE_RUNNERS,
    _require,
    aggregate_given_hours,
    build_rooms_csv,
    check_lesson_teachers,
    clamp_preferred_end,
    corrupt_workbook_duplicate,
    cross_check_progression_hours,
    csv_bytes,
    extract_calendar_spec,
    fill_opening_hours_template,
    fold_dsd_minutes_by_class,
    parse_args,
    permute_workbook_rows,
    plan_teacher_blackout,
    resolve_generation_dates,
    resolve_sources_dir,
    rss_to_mib,
    run_phase_2,
    sample_progression,
    select_room_types_to_merge,
    summarize_progression_risk,
    summarize_snapshot_error,
    summarize_unplaced,
    validate_acceptance_database_urls,
    verify_expected_metrics,
)


def _create_calendar_workbook(path: Path) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Calendário Escolar"
    ws.append(["Início do ano letivo", date(2025, 9, 1)])
    ws.append(["Fim preferencial", date(2026, 6, 26)])
    ws.append(["Fim limite do ano letivo", date(2026, 7, 24)])
    ws.append([])
    ws.append(["Interrupções letivas", "Início", "Fim"])
    ws.append(["Pausa 1", date(2025, 12, 18), date(2026, 1, 2)])
    ws.append(["Pausa 2", date(2026, 3, 28), date(2026, 4, 10)])
    ws.append([])
    ws.append(["Feriados", "Data"])
    ws.append(["Feriado A", date(2025, 10, 5)])
    ws.append(["Feriado Dentro Pausa", date(2025, 12, 25)])
    ws.append(["Feriado Fora Ano", date(2026, 8, 15)])
    ws.append([])
    ws.append(["Fluxos FCT", "Início", "Fim", "Ano"])
    ws.append(["1.º Fluxo", date(2026, 3, 2), date(2026, 5, 8), 12])
    ws.append(["2.º Fluxo", date(2026, 5, 11), date(2026, 7, 3), 11])
    wb.save(path)


def _create_dsd_workbook(path: Path) -> None:
    wb = openpyxl.Workbook()
    ws_dsd = wb.active
    ws_dsd.title = "DSD"
    ws_dsd.append(["Processo", "Nome", "Disciplina"])
    ws_dsd.append(["P001", "Docente 1", "Disciplina 1"])
    ws_dsd.append(["P002", "Docente 2", "Disciplina 2"])
    ws_dsd.append(["P003", "Docente 3", "Disciplina 3"])

    ws_mat = wb.create_sheet("Matrizes")
    ws_mat.append(["Ano", "Turma", "Disciplina", "Curso", "Módulo", "Designação", "Horas"])
    ws_mat.append([10, "Turma A", "Disciplina 1", "Curso 1", "MOD-1", "Módulo 1", 25])
    ws_mat.append([10, "Turma A", "Disciplina 1", "Curso 1", "MOD-2", "Módulo 2", 30])
    ws_mat.append([10, "Turma B", "Disciplina 2", "Curso 1", "MOD-3", "Módulo 3", 20])

    ws_abr = wb.create_sheet("Abreviaturas")
    ws_abr.append(["Código", "Nome"])
    ws_abr.append(["D1", "Disciplina 1"])
    ws_abr.append(["D2", "Disciplina 2"])
    wb.save(path)


def _create_sumarios_workbook(path: Path) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sumários"
    ws.append(["Exportação de Sumários"])
    ws.append(
        [
            "Turma",
            "Disciplina",
            "Docente",
            "Data",
            "Duração",
            "Início",
            "Fim",
            "Módulo",
            "Aula",
            "Tipo",
            "Obs",
            "Dada",
        ]
    )
    ws.append(
        [
            "Turma A",
            "Disciplina 1",
            "Docente 1",
            datetime(2025, 10, 1, 9, 0),
            60,
            "09:00",
            "10:00",
            "MOD-1",
            1,
            "Normal",
            "",
            True,
        ]
    )
    ws.append(
        [
            "Turma A",
            "Disciplina 1",
            "Docente 1",
            datetime(2025, 10, 8, 9, 0),
            90,
            "09:00",
            "10:30",
            "MOD-1",
            2,
            "Normal",
            "",
            True,
        ]
    )
    # Not given: must be ignored
    ws.append(
        [
            "Turma A",
            "Disciplina 1",
            "Docente 1",
            datetime(2025, 10, 9, 9, 0),
            60,
            "09:00",
            "10:00",
            "MOD-1",
            3,
            "Normal",
            "",
            False,
        ]
    )
    # Empty module: must be ignored
    ws.append(
        [
            "Turma A",
            "Disciplina 1",
            "Docente 1",
            datetime(2025, 10, 10, 9, 0),
            60,
            "09:00",
            "10:00",
            "",
            4,
            "Normal",
            "",
            True,
        ]
    )
    # Later given date for cutoff filtering
    ws.append(
        [
            "Turma B",
            "Disciplina 2",
            "Docente 2",
            datetime(2025, 11, 15, 9, 0),
            60,
            "09:00",
            "10:00",
            "MOD-3",
            1,
            "Normal",
            "",
            True,
        ]
    )
    wb.save(path)


def test_parse_args_accepts_valid_options_and_rejects_unsupported_phase(tmp_path: Path):
    assert 1 in PHASE_RUNNERS
    args = parse_args(
        [
            "--handover-dir",
            str(tmp_path),
            "--phase",
            "1",
            "--cutoff-date",
            "2025-10-31",
            "--output-dir",
            str(tmp_path / "out"),
            "--expected-json",
            str(tmp_path / "expected.json"),
        ]
    )
    assert args.handover_dir == tmp_path
    assert args.phase == 1
    assert args.cutoff_date == date(2025, 10, 31)
    assert args.output_dir == tmp_path / "out"
    assert args.expected_json == tmp_path / "expected.json"

    with pytest.raises(SystemExit):
        parse_args(["--handover-dir", str(tmp_path), "--phase", "99"])


def test_resolve_sources_dir_handles_root_and_fontes_subdir(tmp_path: Path):
    assert resolve_sources_dir(tmp_path) == tmp_path

    fontes = tmp_path / "fontes"
    fontes.mkdir()
    assert resolve_sources_dir(tmp_path) == fontes
    assert resolve_sources_dir(fontes) == fontes

    with pytest.raises(FileNotFoundError):
        resolve_sources_dir(tmp_path / "missing")


def test_build_rooms_csv_formats_bom_semicolon_and_filters_active_only():
    rooms = [
        {"codigo": "Sala 1", "tipo": "Normal", "lugares": 28, "ativa": True},
        {"codigo": "Sala 2", "tipo": "Oficina", "lugares": 0, "ativa": True},
        {"codigo": "Sala 3", "tipo": "Normal", "lugares": 20, "ativa": False},
    ]

    all_raw = build_rooms_csv(rooms, active_only=False)
    assert all_raw.startswith(b"\xef\xbb\xbf")
    all_rows = list(csv.reader(io.StringIO(all_raw.decode("utf-8-sig")), delimiter=";"))
    assert all_rows == [
        ["Nome da sala", "Tipo de sala", "Capacidade"],
        ["Sala 1", "Normal", "28"],
        ["Sala 2", "Oficina", "0"],
        ["Sala 3", "Normal", "20"],
    ]

    active_raw = build_rooms_csv(rooms, active_only=True)
    active_rows = list(csv.reader(io.StringIO(active_raw.decode("utf-8-sig")), delimiter=";"))
    assert active_rows == [
        ["Nome da sala", "Tipo de sala", "Capacidade"],
        ["Sala 1", "Normal", "28"],
    ]


def test_extract_calendar_spec_parses_dates_breaks_holidays_and_flows(tmp_path: Path):
    cal_path = tmp_path / "Calendario.xlsx"
    _create_calendar_workbook(cal_path)

    spec = extract_calendar_spec(cal_path)

    assert spec.school_start_date == date(2025, 9, 1)
    assert spec.preferred_end_date == date(2026, 6, 26)
    assert spec.school_hard_end_date == date(2026, 7, 24)
    assert spec.breaks == [
        ("Pausa 1", date(2025, 12, 18), date(2026, 1, 2)),
        ("Pausa 2", date(2026, 3, 28), date(2026, 4, 10)),
    ]
    assert spec.general_holidays == [("Feriado A", date(2025, 10, 5))]
    assert spec.internship_flows == [
        ("1.º Fluxo", date(2026, 3, 2), date(2026, 5, 8), 12),
        ("2.º Fluxo", date(2026, 5, 11), date(2026, 7, 3), 11),
    ]


def test_aggregate_given_hours_respects_cutoff_and_auto_latest_date(tmp_path: Path):
    sum_path = tmp_path / "Sumarios.xlsx"
    _create_sumarios_workbook(sum_path)

    hours_all, auto_cutoff = aggregate_given_hours(sum_path)
    assert auto_cutoff == date(2025, 11, 15)
    assert hours_all == {
        ("Turma A", "Disciplina 1", "MOD-1"): 2.5,
        ("Turma B", "Disciplina 2", "MOD-3"): 1.0,
    }

    hours_cut, explicit_cutoff = aggregate_given_hours(sum_path, cutoff_date=date(2025, 10, 31))
    assert explicit_cutoff == date(2025, 10, 31)
    assert hours_cut == {("Turma A", "Disciplina 1", "MOD-1"): 2.5}


def test_fill_opening_hours_template_populates_matching_rows():
    template_raw = csv_bytes(
        ["Nome da turma", "Nome da disciplina", "Código do módulo", "Horas já dadas"],
        [
            ["Turma A", "Disciplina 1", "MOD-1", "0"],
            ["Turma A", "Disciplina 1", "MOD-2", "0"],
            ["Turma B", "Disciplina 2", "MOD-3", "0"],
        ],
    )
    filled_raw, matched_rows, matched_hours, unmatched = fill_opening_hours_template(
        template_raw,
        {
            ("Turma A", "Disciplina 1", "MOD-1"): 2.5,
            ("Turma C", "Disciplina 9", "MOD-9"): 5.0,
        },
    )

    assert matched_rows == 1
    assert matched_hours == 2.5
    assert unmatched == {("Turma C", "Disciplina 9", "MOD-9"): 5.0}
    rows = list(csv.reader(io.StringIO(filled_raw.decode("utf-8-sig")), delimiter=";"))
    assert rows == [
        ["Nome da turma", "Nome da disciplina", "Código do módulo", "Horas já dadas"],
        ["Turma A", "Disciplina 1", "MOD-1", "2.5"],
        ["Turma A", "Disciplina 1", "MOD-2", "0"],
        ["Turma B", "Disciplina 2", "MOD-3", "0"],
    ]


def test_fill_opening_hours_template_returns_only_matched_totals_and_unmatched_keys():
    template_raw = csv_bytes(
        ["Nome da turma", "Nome da disciplina", "Código do módulo", "Horas já dadas"],
        [["Turma A", "Disciplina 1", "MOD-1", "0"]],
    )
    filled_raw, matched_rows, matched_hours, unmatched = fill_opening_hours_template(
        template_raw,
        {
            ("Turma A", "Disciplina 1", "MOD-1"): 2.5,
            ("Turma A", "Disciplina 2", "MOD-9"): 4.0,
        },
    )

    assert matched_rows == 1
    assert matched_hours == 2.5
    assert unmatched == {("Turma A", "Disciplina 2", "MOD-9"): 4.0}
    rows = list(csv.reader(io.StringIO(filled_raw.decode("utf-8-sig")), delimiter=";"))
    assert rows == [
        ["Nome da turma", "Nome da disciplina", "Código do módulo", "Horas já dadas"],
        ["Turma A", "Disciplina 1", "MOD-1", "2.5"],
    ]


def test_permute_workbook_rows_preserves_module_order_within_class_subject(tmp_path: Path):
    src = tmp_path / "DSD.xlsx"
    dst = tmp_path / "DSD_perm.xlsx"
    _create_dsd_workbook(src)

    permute_workbook_rows(src, dst, seed=7)

    wb = openpyxl.load_workbook(dst, read_only=True, data_only=True)
    dsd_procs = sorted(r[0] for r in wb["DSD"].iter_rows(min_row=2, values_only=True))
    assert dsd_procs == ["P001", "P002", "P003"]

    mat_rows = list(wb["Matrizes"].iter_rows(min_row=2, values_only=True))
    turma_a_mods = [r[4] for r in mat_rows if r[1] == "Turma A" and r[2] == "Disciplina 1"]
    assert turma_a_mods == ["MOD-1", "MOD-2"]

    abr_codes = sorted(r[0] for r in wb["Abreviaturas"].iter_rows(min_row=2, values_only=True))
    assert abr_codes == ["D1", "D2"]


def test_corrupt_workbook_duplicate_copies_row2_to_row3(tmp_path: Path):
    src = tmp_path / "DSD.xlsx"
    dst = tmp_path / "DSD_bad.xlsx"
    _create_dsd_workbook(src)

    corrupt_workbook_duplicate(src, dst, sheet="DSD", col=1)

    wb = openpyxl.load_workbook(dst, read_only=True, data_only=True)
    ws = wb["DSD"]
    rows = list(ws.iter_rows(min_row=2, max_row=3, values_only=True))
    assert rows[0][0] == "P001"
    assert rows[1][0] == "P001"


def test_verify_expected_metrics_detects_mismatches():
    measured = {"classes": 10, "credited_hours": 12.5, "ok": True}
    assert verify_expected_metrics(measured, {"classes": 10, "credited_hours": 12.5}) == []

    mismatches = verify_expected_metrics(
        measured, {"classes": 11, "credited_hours": 12.5, "missing_key": 1}
    )
    assert len(mismatches) == 2
    assert any("classes" in msg for msg in mismatches)
    assert any("missing_key" in msg for msg in mismatches)


@pytest.mark.parametrize(
    ("db_url", "bootstrap_url"),
    [
        (
            "postgresql+asyncpg://app:pw@localhost:5432/cronos_test_db",
            "postgresql+asyncpg://migrator:pw2@localhost:5432/cronos_test_db",
        ),
        (
            "postgresql+asyncpg://app:pw@127.0.0.1/cronos_acceptance_db",
            "postgresql://migrator:pw2@127.0.0.1:5432/cronos_acceptance_db",
        ),
        (
            "postgresql+asyncpg://app:pw@db:5432/cronos_acceptance_p1",
            "postgresql+asyncpg://migrator:pw2@db:5432/cronos_acceptance_p1",
        ),
        (
            "postgresql+asyncpg://app:pw@[::1]:5432/cronos_test",
            "postgresql+asyncpg://migrator:pw2@[::1]:5432/cronos_test",
        ),
    ],
)
def test_validate_acceptance_database_urls_accepts_local_test_and_acceptance_dbs(
    db_url: str, bootstrap_url: str
):
    validate_acceptance_database_urls(db_url, bootstrap_url)


@pytest.mark.parametrize(
    ("db_url", "bootstrap_url"),
    [
        # Remote host
        (
            "postgresql+asyncpg://app:pw@prod.example.com:5432/cronos_acceptance_db",
            "postgresql+asyncpg://migrator:pw@prod.example.com:5432/cronos_acceptance_db",
        ),
        # Disallowed database names
        (
            "postgresql+asyncpg://app:pw@localhost:5432/cronos_db",
            "postgresql+asyncpg://migrator:pw@localhost:5432/cronos_db",
        ),
        (
            "postgresql+asyncpg://app:pw@localhost:5432/production",
            "postgresql+asyncpg://migrator:pw@localhost:5432/production",
        ),
        (
            "postgresql+asyncpg://app:pw@localhost:5432/cronos_ci_db",
            "postgresql+asyncpg://migrator:pw@localhost:5432/cronos_ci_db",
        ),
        # Mismatched host / port / database
        (
            "postgresql+asyncpg://app:pw@localhost:5432/cronos_test_db",
            "postgresql+asyncpg://migrator:pw@127.0.0.1:5432/cronos_test_db",
        ),
        (
            "postgresql+asyncpg://app:pw@localhost:5432/cronos_test_db",
            "postgresql+asyncpg://migrator:pw@localhost:5433/cronos_test_db",
        ),
        (
            "postgresql+asyncpg://app:pw@localhost:5432/cronos_test_db",
            "postgresql+asyncpg://migrator:pw@localhost:5432/cronos_acceptance_db",
        ),
        # Non-PostgreSQL or invalid URL
        (
            "sqlite:///cronos_test_db.sqlite",
            "sqlite:///cronos_test_db.sqlite",
        ),
        (
            "not-a-valid-url",
            "postgresql+asyncpg://migrator:pw@localhost:5432/cronos_test_db",
        ),
    ],
)
def test_validate_acceptance_database_urls_rejects_unsafe_or_mismatched_urls(
    db_url: str, bootstrap_url: str
):
    with pytest.raises((ValueError, RuntimeError)):
        validate_acceptance_database_urls(db_url, bootstrap_url)


def test_extract_calendar_spec_keeps_holiday_with_fim_keyword_under_feriados(tmp_path: Path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Calendário Escolar"
    ws.append(["Início do ano letivo", date(2025, 9, 1)])
    ws.append(["Fim limite do ano letivo", date(2026, 7, 24)])
    ws.append([])
    ws.append(["Feriados", "Data"])
    ws.append(["Fim de Ano", date(2025, 12, 31)])
    ws.append(["Início do Verão", date(2026, 6, 21)])
    cal_path = tmp_path / "Calendario_holiday_fim.xlsx"
    wb.save(cal_path)

    spec = extract_calendar_spec(cal_path)

    assert spec.school_start_date == date(2025, 9, 1)
    assert spec.school_hard_end_date == date(2026, 7, 24)
    assert spec.general_holidays == [
        ("Fim de Ano", date(2025, 12, 31)),
        ("Início do Verão", date(2026, 6, 21)),
    ]


def test_aggregate_given_hours_skips_none_duration(tmp_path: Path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sumários"
    ws.append(["Exportação de Sumários"])
    ws.append(
        [
            "Turma",
            "Disciplina",
            "Docente",
            "Data",
            "Duração",
            "Início",
            "Fim",
            "Módulo",
            "Aula",
            "Tipo",
            "Obs",
            "Dada",
        ]
    )
    ws.append(
        [
            "Turma A",
            "Disciplina 1",
            "Docente 1",
            datetime(2025, 10, 1, 9, 0),
            None,
            "09:00",
            "10:00",
            "MOD-1",
            1,
            "Normal",
            "",
            True,
        ]
    )
    ws.append(
        [
            "Turma A",
            "Disciplina 1",
            "Docente 1",
            datetime(2025, 10, 2, 9, 0),
            60,
            "09:00",
            "10:00",
            "MOD-1",
            2,
            "Normal",
            "",
            True,
        ]
    )
    sum_path = tmp_path / "Sumarios_none_dur.xlsx"
    wb.save(sum_path)

    hours, cutoff = aggregate_given_hours(sum_path)
    assert cutoff == date(2025, 10, 2)
    assert hours == {("Turma A", "Disciplina 1", "MOD-1"): 1.0}


def test_require_raises_assertion_error_when_false():
    _require(True, "should not raise")
    with pytest.raises(AssertionError, match="boom"):
        _require(False, "boom")


def test_parse_args_accepts_phase_2_and_parses_generation_dates(tmp_path: Path):
    assert PHASE_RUNNERS[2] is run_phase_2

    args = parse_args(
        [
            "--handover-dir",
            str(tmp_path),
            "--phase",
            "2",
            "--generation-start",
            "2030-09-01",
            "--preferred-end",
            "2030-07-01",
            "--hard-end",
            "2030-07-31",
        ]
    )
    assert args.phase == 2
    assert args.generation_start == date(2030, 9, 1)
    assert args.preferred_end == date(2030, 7, 1)
    assert args.hard_end == date(2030, 7, 31)


def test_resolve_generation_dates_prefers_cli_then_existing_and_validates():
    existing = (date(2026, 9, 1), date(2027, 6, 30), date(2027, 7, 31))
    assert (
        resolve_generation_dates(
            start=None,
            preferred_end=None,
            hard_end=None,
            existing_start=existing[0],
            existing_preferred_end=existing[1],
            existing_hard_end=existing[2],
        )
        == existing
    )

    assert resolve_generation_dates(
        start=date(2026, 9, 15),
        preferred_end=None,
        hard_end=date(2027, 7, 15),
        existing_start=existing[0],
        existing_preferred_end=existing[1],
        existing_hard_end=existing[2],
    ) == (date(2026, 9, 15), date(2027, 6, 30), date(2027, 7, 15))

    with pytest.raises(ValueError, match="preferred-end"):
        resolve_generation_dates(
            start=date(2026, 9, 1),
            preferred_end=None,
            hard_end=date(2027, 7, 31),
            existing_start=None,
            existing_preferred_end=None,
            existing_hard_end=None,
        )
    with pytest.raises(ValueError, match="Invalid generation dates"):
        resolve_generation_dates(
            start=date(2027, 8, 1),
            preferred_end=date(2027, 7, 1),
            hard_end=date(2027, 7, 31),
            existing_start=None,
            existing_preferred_end=None,
            existing_hard_end=None,
        )


def test_clamp_preferred_end_keeps_it_inside_the_new_year_window():
    start = date(2027, 1, 4)
    hard_end = date(2027, 7, 30)
    assert clamp_preferred_end(date(2026, 7, 1), start, hard_end) == start
    assert clamp_preferred_end(date(2027, 9, 1), start, hard_end) == hard_end
    assert clamp_preferred_end(date(2027, 6, 30), start, hard_end) == date(2027, 6, 30)


def test_summarize_unplaced_reports_totals_per_class_and_cause_counts():
    summary = summarize_unplaced(
        [
            {"class_id": 10, "unplaced_minutes": 60, "cause_code": "INSUFFICIENT_TEACHER_TIME"},
            {"class_id": 10, "unplaced_minutes": 30, "cause_code": "INSUFFICIENT_CLASS_TIME"},
            {"class_id": 20, "unplaced_minutes": 45, "cause_code": "INSUFFICIENT_TEACHER_TIME"},
            {"class_id": 20, "unplaced_minutes": 0, "cause_code": "INSUFFICIENT_CLASS_TIME"},
            {
                "class_id": 30,
                "unplaced_minutes": 50,
                "cause_code": "JOINT_NO_COMMON_TIME",
                "teaching_unit_key": "J:1",
            },
            {
                "class_id": 40,
                "unplaced_minutes": 50,
                "cause_code": "JOINT_NO_COMMON_TIME",
                "teaching_unit_key": "J:1",
            },
        ]
    )
    assert summary == {
        "total_minutes": 185,
        "classes_with_unplaced": 4,
        "minutes_by_class": {"10": 90, "20": 45, "30": 50, "40": 50},
        "cause_counts": {
            "INSUFFICIENT_CLASS_TIME": 1,
            "INSUFFICIENT_TEACHER_TIME": 2,
            "JOINT_NO_COMMON_TIME": 2,
        },
        "cause_minutes": {
            "INSUFFICIENT_CLASS_TIME": 30,
            "INSUFFICIENT_TEACHER_TIME": 105,
            "JOINT_NO_COMMON_TIME": 50,
        },
    }


def test_summarize_unplaced_counts_every_module_of_a_unit_once():
    def row(class_id, unit, module_id):
        return {
            "class_id": class_id,
            "unplaced_minutes": 100,
            "cause_code": "INSUFFICIENT_TEACHER_TIME",
            "teaching_unit_key": unit,
            "module_id": module_id,
        }

    summary = summarize_unplaced(
        [row(10, "A:1", 1), row(10, "A:1", 2), row(20, "J:1", 3), row(30, "J:1", 3)]
    )

    assert summary["total_minutes"] == 300
    assert summary["cause_minutes"] == {"INSUFFICIENT_TEACHER_TIME": 300}


def test_summarize_progression_risk_counts_statuses_flags_and_estimate():
    progression = {
        "is_estimate": True,
        "classes": [
            {"risk_status": "DOES_NOT_FIT", "above_35_hours": True},
            {"risk_status": "DOES_NOT_FIT", "above_35_hours": False},
            {"risk_status": "NEEDS_EXTENSION", "above_35_hours": True},
            {"risk_status": "ON_TRACK", "above_35_hours": False},
        ],
    }
    assert summarize_progression_risk(progression) == {
        "classes_by_risk_status": {
            "DOES_NOT_FIT": 2,
            "NEEDS_EXTENSION": 1,
            "ON_TRACK": 1,
        },
        "classes_above_35_hours": 2,
        "is_estimate": True,
    }


def test_sample_progression_prefers_at_risk_classes_and_highest_teacher_load():
    classes = [
        {
            "class_id": 1,
            "class_name": "A",
            "risk_status": "ON_TRACK",
            "total_minutes": 100,
            "executed_minutes": 10,
            "remaining_minutes": 90,
            "required_weekly_hours": 2.0,
            "weeks_left": 10.0,
        },
        {
            "class_id": 2,
            "class_name": "B",
            "risk_status": "NEEDS_EXTENSION",
            "total_minutes": 200,
            "executed_minutes": 20,
            "remaining_minutes": 180,
            "required_weekly_hours": 4.0,
            "weeks_left": 9.0,
        },
        {
            "class_id": 3,
            "class_name": "C",
            "risk_status": "ON_TRACK",
            "total_minutes": 300,
            "executed_minutes": 30,
            "remaining_minutes": 270,
            "required_weekly_hours": 6.0,
            "weeks_left": 8.0,
        },
        {
            "class_id": 4,
            "class_name": "D",
            "risk_status": "DOES_NOT_FIT",
            "total_minutes": 400,
            "executed_minutes": 40,
            "remaining_minutes": 360,
            "required_weekly_hours": 8.0,
            "weeks_left": 7.0,
        },
    ]
    teachers = [
        {
            "teacher_id": 1,
            "teacher_name": "T1",
            "total_minutes": 100,
            "executed_minutes": 0,
            "remaining_minutes": 100,
            "required_weekly_hours": 5.0,
        },
        {
            "teacher_id": 2,
            "teacher_name": "T2",
            "total_minutes": 100,
            "executed_minutes": 0,
            "remaining_minutes": 100,
            "required_weekly_hours": None,
        },
        {
            "teacher_id": 3,
            "teacher_name": "T3",
            "total_minutes": 200,
            "executed_minutes": 20,
            "remaining_minutes": 180,
            "required_weekly_hours": 7.5,
        },
    ]

    sample = sample_progression(classes, teachers)

    assert [item["class_id"] for item in sample["classes"]] == [2, 4, 1]
    assert sample["classes"][0]["pace"] == 4.0
    assert [item["teacher_id"] for item in sample["teachers"]] == [3, 1]
    assert sample["teachers"][0] == {
        "teacher_id": 3,
        "teacher_name": "T3",
        "total_minutes": 200,
        "executed_minutes": 20,
        "remaining_minutes": 180,
        "required_weekly_hours": 7.5,
        "pace": 7.5,
    }


def test_sample_progression_falls_back_to_first_three_classes():
    classes = [
        {
            "class_id": i,
            "class_name": f"C{i}",
            "risk_status": "ON_TRACK",
            "total_minutes": 60,
            "executed_minutes": 0,
            "remaining_minutes": 60,
            "required_weekly_hours": 1.0,
            "weeks_left": 4.0,
        }
        for i in (1, 2, 3, 4)
    ]
    assert [c["class_id"] for c in sample_progression(classes, [])["classes"]] == [1, 2, 3]


def test_check_lesson_teachers_flags_teacher_of_another_module():
    expected = {(1, 101): 7, (2, 102): 8}
    result = check_lesson_teachers(
        [
            {"teacher_id": 7, "assignment_id": 1, "module_id": 101},
            {"teacher_id": 8, "assignment_id": 2, "module_id": 102},
            {"teacher_id": 7, "assignment_id": 2, "module_id": 102},
        ],
        expected,
    )
    assert result["checked"] == 3
    assert result["mismatch_count"] == 1
    assert result["mismatches"] == [
        {
            "assignment_id": 2,
            "module_id": 102,
            "expected_teacher_id": 8,
            "actual_teacher_id": 7,
        }
    ]


def test_cross_check_progression_hours_reports_dsd_and_sumarios_mismatches():
    classes = [
        {"class_name": "A", "total_minutes": 1800, "executed_minutes": 300},
        {"class_name": "B", "total_minutes": 1200, "executed_minutes": 120},
    ]
    result = cross_check_progression_hours(
        classes,
        {"A": 1800.0, "B": 1200.0},
        {"A": 300.0, "B": 0.0},
    )
    assert result == {
        "checked": 2,
        "mismatch_count": 1,
        "mismatches": [
            {
                "class_name": "B",
                "field": "executed_minutes",
                "expected": 0.0,
                "actual": 120.0,
            }
        ],
    }

    mismatch = cross_check_progression_hours(
        [{"class_name": "A", "total_minutes": 1700, "executed_minutes": 300}],
        {"A": 1800.0},
        {"A": 300.0},
    )
    assert mismatch["mismatch_count"] == 1
    assert mismatch["mismatches"][0]["field"] == "total_minutes"


def test_cross_check_progression_hours_flags_classes_missing_from_either_side():
    classes = [
        {"class_name": "A", "total_minutes": 1800, "executed_minutes": 300},
        {"class_name": "D", "total_minutes": 600, "executed_minutes": 0},
    ]
    result = cross_check_progression_hours(
        classes,
        {"A": 1800.0, "B": 1200.0},
        {"A": 300.0, "B": 0.0},
    )
    fields = sorted((item["class_name"], item["field"]) for item in result["mismatches"])
    assert fields == [
        ("B", "missing_from_progression"),
        ("B", "missing_from_progression"),
        ("D", "missing_from_dsd"),
        ("D", "missing_from_sumarios"),
    ]
    assert result["mismatch_count"] == 4


def test_select_room_types_to_merge_folds_source_type_name():
    rows = [
        (1, "Sala"),
        (2, " SALA "),
        (3, "Pavilhão/Desporto"),
        (4, "Normal"),
        (5, "Exterior"),
    ]
    assert select_room_types_to_merge(rows) == [1, 2]


def test_summarize_snapshot_error_reports_only_grouped_counts():
    message = summarize_snapshot_error(
        "NO_ELIGIBLE_ROOM",
        {
            "room_issues": [
                {
                    "class_id": 1,
                    "class_name": "Turma Secreta",
                    "subject_id": 9,
                    "subject_name": "Disciplina Secreta",
                    "required_room_type_name": "Normal",
                    "reason": "NO_ROOM_OF_TYPE",
                },
                {
                    "class_id": 2,
                    "class_name": "Outra Turma",
                    "subject_id": 9,
                    "subject_name": "Disciplina Secreta",
                    "required_room_type_name": "Normal",
                    "reason": "NO_ROOM_OF_TYPE",
                },
                {
                    "class_id": 3,
                    "class_name": "Terceira",
                    "subject_id": 8,
                    "subject_name": "Outra Disciplina",
                    "required_room_type_name": "Laboratório",
                    "reason": "NO_ROOM_CAPACITY",
                },
            ]
        },
    )
    assert "NO_ELIGIBLE_ROOM" in message
    assert "room_issues=3" in message
    assert "NO_ROOM_OF_TYPE" in message
    assert "NO_ROOM_CAPACITY" in message
    assert "'Normal': 2" in message
    assert "'Laboratório': 1" in message
    assert "Turma Secreta" not in message
    assert "Disciplina Secreta" not in message


def test_fold_dsd_minutes_by_class_sums_raw_minutes():
    totals = fold_dsd_minutes_by_class(
        [("Turma A", 1500), ("Turma A", 900), ("Turma B", 1200), ("Turma C", None)]
    )
    assert totals == {"Turma A": 2400, "Turma B": 1200, "Turma C": 0}


def test_plan_teacher_blackout_marks_weekdays_until_capacity_below_demand():
    slots = [
        {"day_of_week": day, "minutes": 60, "slot_id": day * 10 + idx}
        for day in (0, 1, 2, 3, 4)
        for idx in range(3)
    ]
    plan = plan_teacher_blackout(slots, remaining_minutes=600, weeks_left=2.0)
    # Each weekday provides 180 min/week -> 360 min over 2 weeks.
    # Need capacity < 600: blacking out 2 weekdays leaves 3*360 = 1080 (still >=),
    # 3 weekdays leaves 720 (>=), 4 leaves 360 (< 600).
    assert plan["blackout_days"] == [4, 3, 2, 1]
    assert plan["remaining_capacity_minutes"] == 360.0
    assert plan["blackout_slot_ids"] == [40, 41, 42, 30, 31, 32, 20, 21, 22, 10, 11, 12]

    relax = plan_teacher_blackout(slots, remaining_minutes=300, weeks_left=2.0)
    assert relax["blackout_days"] == [4, 3, 2, 1, 0]
    assert relax["remaining_capacity_minutes"] == 0.0


def test_rss_to_mib_converts_linux_kib_and_macos_bytes():
    assert rss_to_mib(2048, platform="linux") == 2.0
    assert rss_to_mib(2 * 1024 * 1024, platform="darwin") == 2.0


class _DisposableEngine:
    async def dispose(self) -> None:
        return None


class _UnwritableReportPath:
    parent = SimpleNamespace(mkdir=lambda **kwargs: None)

    def __init__(self, name: str) -> None:
        self._name = name

    def __str__(self) -> str:
        return f"/unwritable/{self._name}"

    def write_text(self, *args: object, **kwargs: object) -> None:
        raise OSError("disk full")


class _UnwritableOutputDir:
    def __truediv__(self, name: str) -> _UnwritableReportPath:
        return _UnwritableReportPath(name)


@pytest.mark.asyncio
async def test_run_phase_2_fails_fast_on_progression_hours_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    loaded = SimpleNamespace(
        org_id=1,
        membership_id=1,
        engine=_DisposableEngine(),
        bootstrap_engine=_DisposableEngine(),
        output_dir=tmp_path,
        opening_hours_unmatched_keys=0,
        opening_hours_unmatched_hours=0.0,
        dsd_minutes_by_class={"Turma A": 1800.0},
        given_minutes_by_class={"Turma A": 300.0},
    )
    progression = SimpleNamespace(
        classes=[
            SimpleNamespace(
                class_name="Turma A",
                total_minutes=999.0,
                executed_minutes=300.0,
            )
        ],
        teachers=[],
        is_estimate=False,
    )
    generation_called = False

    async def fake_load_school(config: object, *, label: str, prefix: str):
        return loaded

    async def fake_set_generation_dates(loaded: object, config: object) -> dict[str, str]:
        return {
            "generation_start": "2025-09-01",
            "preferred_end_date": "2026-06-26",
            "hard_end_date": "2026-07-24",
        }

    async def fake_retype_sala_rooms(loaded: object) -> int:
        return 1

    async def fake_read_progression(loaded: object):
        return progression, 0.01

    async def forbidden_run_generation(loaded: object, *, idempotency_key: str):
        nonlocal generation_called
        generation_called = True
        raise AssertionError("generation must not run after an hours mismatch")

    monkeypatch.setattr(school_acceptance, "_load_school", fake_load_school)
    monkeypatch.setattr(school_acceptance, "_set_generation_dates", fake_set_generation_dates)
    monkeypatch.setattr(school_acceptance, "_retype_sala_rooms_to_normal", fake_retype_sala_rooms)
    monkeypatch.setattr(school_acceptance, "_read_progression", fake_read_progression)
    monkeypatch.setattr(school_acceptance, "_run_generation", forbidden_run_generation)

    config = SimpleNamespace(phase=2, output_dir=tmp_path, expected_json=None)

    with pytest.raises(AssertionError, match="Progression hours mismatch DSD/Sumarios"):
        await run_phase_2(config)
    assert generation_called is False
    report = json.loads((tmp_path / "acceptance-phase-2.json").read_text(encoding="utf-8"))
    assert report["failed_at"] == "progression_hours_cross_check"
    assert report["metrics"]["dsd_sumarios_mismatches"] == 1
    assert report["metrics"]["dsd_sumarios_cross_check"]["mismatches"] == [
        {
            "class_name": "Turma A",
            "field": "total_minutes",
            "expected": 1800.0,
            "actual": 999.0,
        }
    ]


@pytest.mark.asyncio
async def test_run_phase_2_persists_collected_metrics_when_a_step_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    loaded = SimpleNamespace(
        org_id=1,
        membership_id=1,
        engine=_DisposableEngine(),
        bootstrap_engine=_DisposableEngine(),
        output_dir=tmp_path,
        opening_hours_unmatched_keys=2,
        opening_hours_unmatched_hours=1.5,
    )

    async def fake_load_school(config: object, *, label: str, prefix: str):
        return loaded

    async def fake_set_generation_dates(loaded: object, config: object) -> dict[str, str]:
        return {
            "generation_start": "2025-09-01",
            "preferred_end_date": "2026-06-26",
            "hard_end_date": "2026-07-24",
        }

    async def failing_retype_sala_rooms(loaded: object) -> int:
        raise RuntimeError("boom")

    monkeypatch.setattr(school_acceptance, "_load_school", fake_load_school)
    monkeypatch.setattr(school_acceptance, "_set_generation_dates", fake_set_generation_dates)
    monkeypatch.setattr(
        school_acceptance,
        "_retype_sala_rooms_to_normal",
        failing_retype_sala_rooms,
    )

    config = SimpleNamespace(phase=2, output_dir=tmp_path, expected_json=None)

    with pytest.raises(RuntimeError, match="boom"):
        await run_phase_2(config)

    report = json.loads((tmp_path / "acceptance-phase-2.json").read_text(encoding="utf-8"))
    assert report["phase"] == 2
    assert report["metrics"]["generation_dates"]["generation_start"] == "2025-09-01"
    assert report["metrics"]["opening_hours_unmatched_keys"] == 2
    assert report["metrics"]["opening_hours_unmatched_hours"] == 1.5
    assert report["failed_at"] == "retype_sala_rooms_to_normal"
    assert report["error"] == "RuntimeError: boom"
    assert report["timings_s"] == {}
    assert report["memory_mib"] == {}


@pytest.mark.asyncio
async def test_run_phase_2_keeps_original_failure_when_report_write_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    loaded = SimpleNamespace(
        org_id=1,
        membership_id=1,
        engine=_DisposableEngine(),
        bootstrap_engine=_DisposableEngine(),
        output_dir=_UnwritableOutputDir(),
        opening_hours_unmatched_keys=2,
        opening_hours_unmatched_hours=1.5,
    )

    async def fake_load_school(config: object, *, label: str, prefix: str):
        return loaded

    async def fake_set_generation_dates(loaded: object, config: object) -> dict[str, str]:
        return {
            "generation_start": "2025-09-01",
            "preferred_end_date": "2026-06-26",
            "hard_end_date": "2026-07-24",
        }

    async def failing_retype_sala_rooms(loaded: object) -> int:
        raise RuntimeError("boom")

    monkeypatch.setattr(school_acceptance, "_load_school", fake_load_school)
    monkeypatch.setattr(school_acceptance, "_set_generation_dates", fake_set_generation_dates)
    monkeypatch.setattr(
        school_acceptance,
        "_retype_sala_rooms_to_normal",
        failing_retype_sala_rooms,
    )

    config = SimpleNamespace(phase=2, output_dir=tmp_path, expected_json=None)

    with pytest.raises(RuntimeError, match="^boom$"):
        await run_phase_2(config)

    stderr = capsys.readouterr().err
    assert "acceptance-phase-2.json" in stderr
    assert "disk full" in stderr
