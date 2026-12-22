"""Phase 4 S3: each rule reads as one European Portuguese sentence (F4-D17)."""

from datetime import date, time

import pytest

from app.scheduler.domain.school_rules import (
    RuleKind,
    RuleTarget,
    SchoolRule,
    TargetKind,
    TargetRole,
    rule_sentence,
)

TEACHER, CLASS, SUBJECT, BUILDING = (
    TargetKind.TEACHER,
    TargetKind.CLASS,
    TargetKind.SUBJECT,
    TargetKind.BUILDING,
)
NAMES = {
    (TEACHER, 1): "Ana Silva",
    (TEACHER, 2): "Rui Costa",
    (CLASS, 1): "10A",
    (CLASS, 2): "10B",
    (SUBJECT, 1): "Matemática",
    (SUBJECT, 2): "Português",
    (BUILDING, 1): "Norte",
    (BUILDING, 2): "Sul",
}
FROM, UNTIL = date(2027, 1, 12), date(2027, 1, 21)


def _rule(kind=RuleKind.UNAVAILABLE, targets=((TEACHER, 1),), lost=0, **fields) -> SchoolRule:
    built = tuple(RuleTarget(*target) for target in targets)
    return SchoolRule(kind=kind, targets=built, target_count=len(built) + lost, **fields)


@pytest.mark.parametrize(
    ("rule", "expected"),
    [
        (
            _rule(
                targets=((TEACHER, 1), (BUILDING, 1)),
                starts_on=FROM,
                ends_on=UNTIL,
                start_time=time(9),
                end_time=time(10),
            ),
            "Ana Silva não está disponível de 12/01/2027 a 21/01/2027, das 09:00 às 10:00, "
            "no edifício Norte",
        ),
        (_rule(), "Ana Silva não está disponível em todos os dias"),
        (
            _rule(targets=((TEACHER, 1), (TEACHER, 2)), starts_on=FROM),
            "Ana Silva e Rui Costa não estão disponíveis a partir de 12/01/2027",
        ),
        (
            _rule(targets=((CLASS, 1),), ends_on=UNTIL),
            "A turma 10A não está disponível até 21/01/2027",
        ),
        (
            _rule(targets=((CLASS, 1), (CLASS, 2)), weekdays=(0, 2)),
            "As turmas 10A e 10B não estão disponíveis às segundas e quartas-feiras",
        ),
        (
            _rule(targets=((TEACHER, 1), (CLASS, 1)), weekdays=(5,)),
            "Ana Silva não está disponível na turma 10A aos sábados",
        ),
        (
            _rule(
                targets=(
                    (TEACHER, 1),
                    (CLASS, 1, TargetRole.EXCEPT),
                    (CLASS, 2, TargetRole.EXCEPT),
                ),
                weekdays=(4, 6),
            ),
            "Ana Silva não está disponível em todas as turmas exceto 10A e 10B "
            "às sextas-feiras e aos domingos",
        ),
        (
            _rule(dates=(FROM,), targets=((TEACHER, 1), (BUILDING, 1), (BUILDING, 2))),
            "Ana Silva não está disponível no dia 12/01/2027, nos edifícios Norte e Sul",
        ),
        (
            _rule(dates=(FROM, UNTIL)),
            "Ana Silva não está disponível nos dias 12/01/2027 e 21/01/2027",
        ),
        (
            _rule(weekdays=(0,), repeat_weeks=2, repeat_anchor=date(2027, 1, 4)),
            "Ana Silva não está disponível às segundas-feiras, de 15 em 15 dias a contar de "
            "04/01/2027",
        ),
        (
            _rule(targets=((CLASS, 1),), lost=1, starts_on=FROM, ends_on=UNTIL),
            "Regra «não disponível» incompleta, porque se apagou um dos elementos a que se "
            "aplicava. Resta: a turma 10A; de 12/01/2027 a 21/01/2027. Confirme a quem se aplica",
        ),
        (
            _rule(targets=((TEACHER, 1), (CLASS, 1, TargetRole.EXCEPT)), lost=1),
            "Regra «não disponível» incompleta, porque se apagou um dos elementos a que se "
            "aplicava. Resta: o professor Ana Silva, exceto a turma 10A; em todos os dias. "
            "Confirme a quem se aplica",
        ),
        (
            _rule(targets=(), lost=2),
            "Regra «não disponível» incompleta, porque se apagaram 2 dos elementos a que se "
            "aplicava. Não resta nenhum; em todos os dias. Confirme a quem se aplica",
        ),
        (
            _rule(
                RuleKind.SWAP_DAY,
                targets=((TEACHER, 1), (BUILDING, 2)),
                params={"from_date": "2027-01-12", "to_date": "2027-01-14"},
            ),
            "Ana Silva troca o dia 12/01/2027 pelo dia 14/01/2027, no edifício Sul",
        ),
        (
            _rule(RuleKind.NO_LESSONS, targets=((SUBJECT, 1), (CLASS, 1)), dates=(FROM,)),
            "Não há aulas de Matemática na turma 10A no dia 12/01/2027",
        ),
        (
            _rule(
                RuleKind.NO_LESSONS,
                targets=((SUBJECT, 1), (SUBJECT, 2), (TEACHER, 1), (CLASS, 2, TargetRole.EXCEPT)),
            ),
            "Não há aulas de Matemática e Português com Ana Silva em todas as turmas exceto 10B "
            "em todos os dias",
        ),
        (
            _rule(RuleKind.TEACHER_HOURS, params={"min_minutes": 720, "max_minutes": 720}),
            "Ana Silva tem exatamente 12 horas por semana",
        ),
        (
            _rule(
                RuleKind.TEACHER_HOURS,
                targets=((TEACHER, 1), (CLASS, 1), (CLASS, 2)),
                params={"min_minutes": 60, "max_minutes": 150, "proportional": True},
                starts_on=FROM,
                ends_on=UNTIL,
            ),
            "Ana Silva tem no mínimo 1 hora e no máximo 2 horas e 30 minutos por semana "
            "nas turmas 10A e 10B de 12/01/2027 a 21/01/2027, proporcional nas semanas "
            "incompletas",
        ),
    ],
)
def test_rule_reads_as_one_sentence(rule, expected):
    assert rule_sentence(rule, NAMES) == expected
