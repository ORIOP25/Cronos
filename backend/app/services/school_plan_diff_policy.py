"""Pure comparison of the school plan file with the current school (F1-D17..D23, W01..W18).

The service loads ``SchoolState`` with set-based queries; this module decides what changes, what
must be asked and what is refused. No SQLAlchemy, no framework. Module values in the state are
the effective ones (own value, else link teacher, catalogue hours, catalogue order).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace

from app.services.bulk_import_policy import BulkImportIssue
from app.services.school_plan_policy import (
    DSD,
    MATRIX,
    PlanModule,
    PlanTeacher,
    SchoolPlan,
    _key,
)

TEACHER_KINDS = frozenset({"teacher_added", "teacher_updated", "teacher_archived"})


@dataclass(frozen=True)
class StateTeacher:
    id: int
    process_number: str | None
    name: str
    active: bool  # not archived
    has_access: bool


@dataclass(frozen=True)
class StateModule:
    id: int
    code: str | None
    name: str
    minutes: int
    order: int


@dataclass(frozen=True)
class StateSubject:
    id: int
    name: str
    external_code: str | None
    modules: tuple[StateModule, ...]


@dataclass(frozen=True)
class StateClassModule:
    module_id: int
    teacher_id: int | None
    minutes: int
    order: int


@dataclass(frozen=True)
class StateClassSubject:
    subject_id: int
    teacher_id: int | None  # the default teacher of the link
    modules: tuple[StateClassModule, ...]


@dataclass(frozen=True)
class StateClass:
    id: int
    name: str
    external_code: str | None
    grade: int
    size: int
    subjects: tuple[StateClassSubject, ...]


@dataclass(frozen=True)
class StateJointGroup:
    subject_id: int
    class_ids: frozenset[int]
    module_ids: frozenset[int]
    id: int = 0


@dataclass(frozen=True)
class SchoolState:
    school_year_start: int | None
    teachers: tuple[StateTeacher, ...]
    subjects: tuple[StateSubject, ...]
    classes: tuple[StateClass, ...]
    joint_groups: tuple[StateJointGroup, ...]
    given_minutes: Mapping[tuple[int, int], int]  # (class id, module id)
    debt_minutes: Mapping[tuple[int, int], int]


@dataclass(frozen=True)
class PlanAnswers:
    class_sizes: Mapping[str, int]
    joint_partners: Mapping[str, str]


@dataclass(frozen=True)
class PlanChange:
    kind: str
    class_code: str | None = None
    subject: str | None = None
    module_code: str | None = None
    module_name: str | None = None
    teacher: str | None = None
    before: str | None = None
    after: str | None = None


@dataclass(frozen=True)
class PlanNewClass:
    class_code: str
    course: str
    grade_level: int
    size: int | None
    module_count: int
    required_minutes: int


@dataclass(frozen=True)
class PlanJointPair:
    class_code: str
    partner_code: str
    subject_count: int
    module_count: int
    source: str


@dataclass(frozen=True)
class PlanQuestion:
    kind: str
    class_code: str
    candidates: tuple[str, ...] = ()


@dataclass(frozen=True)
class ResolvedModule:
    row: int
    code: str
    name: str
    minutes: int  # a joint zero module has the hours of its partner (F1-D20)
    position: int  # order in the class and subject
    teacher_process: str | None
    joint_with: str | None  # class code of the partner when the file gave 0 hours
    unresolved: bool = False  # 0 hours and no partner yet: hours are not compared


@dataclass(frozen=True)
class ResolvedSubject:
    name: str
    abbreviation: str | None
    modules: tuple[ResolvedModule, ...]


@dataclass(frozen=True)
class ResolvedClass:
    code: str
    course: str
    grade: int
    class_id: int | None
    size: int | None
    subjects: tuple[ResolvedSubject, ...]


@dataclass(frozen=True)
class FileGroup:
    subject: str  # folded subject name
    subject_name: str
    classes: frozenset[str]
    modules: frozenset[str]  # folded module codes


@dataclass(frozen=True)
class PlanComparison:
    classes: tuple[ResolvedClass, ...] = ()
    changes: tuple[PlanChange, ...] = ()  # every change, for the counts and the commit
    listed: tuple[PlanChange, ...] = ()  # the detail shown: teachers and classes that already exist
    new_classes: tuple[PlanNewClass, ...] = ()
    joint_pairs: tuple[PlanJointPair, ...] = ()
    questions: tuple[PlanQuestion, ...] = ()
    issues: tuple[BulkImportIssue, ...] = ()
    counts: Mapping[str, int] = field(default_factory=dict)
    change_counts: Mapping[str, int] = field(default_factory=dict)
    can_commit: bool = False
    joint_groups: tuple[FileGroup, ...] = ()


def _hours(minutes: int) -> str:
    return f"{minutes / 60:g} h"


def _issue(
    severity: str, code: str, sheet: str, line: int | None, column: str | None, message: str
):
    field_ref = f"{column}{line}" if column and line else None
    return BulkImportIssue(code, severity, sheet, line, field_ref, message)  # type: ignore[arg-type]


def _group_by_class(plan: SchoolPlan) -> dict[str, list[PlanModule]]:
    classes: dict[str, list[PlanModule]] = defaultdict(list)
    for module in plan.modules:
        classes[module.class_code].append(module)
    return classes


def _module_key(module: PlanModule) -> tuple[str, str]:
    return _key(module.subject), _key(module.code)


@dataclass(frozen=True)
class _Pairing:
    partners: dict[str, tuple[str, str]]  # class code -> (partner code, source)
    questions: tuple[PlanQuestion, ...]
    issues: tuple[BulkImportIssue, ...]


def _find_partners(
    classes: Mapping[str, list[PlanModule]], state: SchoolState, answers: PlanAnswers
) -> _Pairing:
    """F1-D19: the partner has the same grade, every zero module with hours and the same teacher."""
    partners: dict[str, tuple[str, str]] = {}
    questions: list[PlanQuestion] = []
    issues: list[BulkImportIssue] = []
    with_hours = {
        code: {_module_key(m): m for m in rows if m.minutes} for code, rows in classes.items()
    }
    state_ids = {c.name: c.id for c in state.classes} | {
        c.external_code: c.id for c in state.classes if c.external_code
    }
    for code, rows in classes.items():
        zero = [m for m in rows if m.minutes == 0]
        if not zero:
            continue
        candidates = sorted(
            other
            for other, other_rows in classes.items()
            if other != code
            and other_rows[0].grade == rows[0].grade
            and all(
                (found := with_hours[other].get(_module_key(m))) is not None
                and found.teacher_process == m.teacher_process
                for m in zero
            )
        )
        answer = answers.joint_partners.get(code)
        if answer is not None:
            if answer in candidates:
                partners[code] = (answer, "answered")
            else:
                issues.append(
                    _issue(
                        "error",
                        "joint_partner_invalid",
                        MATRIX,
                        zero[0].row,
                        "G",
                        f"{answer} não é uma turma possível para o par de {code}.",
                    )
                )
        elif len(candidates) == 1:
            partners[code] = (candidates[0], "deduced")
        elif not candidates:
            issues.append(
                _issue(
                    "error",
                    "joint_partner_not_found",
                    MATRIX,
                    zero[0].row,
                    "G",
                    f"A turma {code} tem módulos com 0 horas, mas nenhuma turma do {rows[0].grade}.º ano "
                    "tem todos esses módulos com horas e o mesmo docente.",
                )
            )
        else:
            existing = [
                c for c in candidates if _share_group(state, state_ids.get(code), state_ids.get(c))
            ]
            if len(existing) == 1:
                partners[code] = (existing[0], "existing")
            else:
                questions.append(PlanQuestion("joint_partner", code, tuple(candidates)))
    return _Pairing(partners, tuple(questions), tuple(issues))


def _share_group(state: SchoolState, class_id: int | None, other_id: int | None) -> bool:
    return (
        class_id is not None
        and other_id is not None
        and any({class_id, other_id} <= group.class_ids for group in state.joint_groups)
    )


def _resolve_classes(
    classes: Mapping[str, list[PlanModule]],
    pairing: _Pairing,
    state: SchoolState,
    answers: PlanAnswers,
    abbreviations: Mapping[str, str],
) -> tuple[ResolvedClass, ...]:
    by_external = {c.external_code: c for c in state.classes if c.external_code}
    by_name = {c.name: c for c in state.classes}
    resolved = []
    for code, rows in classes.items():
        existing = by_external.get(code) or by_name.get(code)
        partner = pairing.partners.get(code, (None, ""))[0]
        subjects: dict[str, tuple[str, list[ResolvedModule]]] = {}
        for module in rows:
            minutes, joint_with, unresolved = module.minutes, None, False
            if module.minutes == 0 and partner:
                joint_with = partner
                minutes = next(
                    (m.minutes for m in classes[partner] if _module_key(m) == _module_key(module)),
                    0,
                )
            elif module.minutes == 0:
                unresolved = True
            _, modules = subjects.setdefault(_key(module.subject), (module.subject, []))
            modules.append(
                ResolvedModule(
                    module.row,
                    module.code,
                    module.name,
                    minutes,
                    len(modules),
                    module.teacher_process,
                    joint_with,
                    unresolved,
                )
            )
        resolved.append(
            ResolvedClass(
                code,
                rows[0].course,
                rows[0].grade,
                existing.id if existing else None,
                existing.size if existing else answers.class_sizes.get(code),
                tuple(
                    ResolvedSubject(name, abbreviations.get(_key(name)), tuple(ms))
                    for name, ms in subjects.values()
                ),
            )
        )
    return tuple(resolved)


def resolve_teachers(
    plan: SchoolPlan, state: SchoolState
) -> tuple[dict[str, StateTeacher | None], list[BulkImportIssue]]:
    """The school teacher of each person in the file: by process number, else by a unique name.

    A school teacher without a process number whose name is the same (folded) is the same
    person (the number gets filled in); two such names cannot be told apart and are refused.
    """
    by_process = {t.process_number: t for t in state.teachers if t.process_number}
    unnumbered: dict[str, list[StateTeacher]] = defaultdict(list)
    for teacher in state.teachers:
        if not teacher.process_number:
            unnumbered[_key(teacher.name)].append(teacher)
    found: dict[str, StateTeacher | None] = {}
    issues: list[BulkImportIssue] = []
    wanting: dict[str, int] = defaultdict(int)  # file rows that need a name match, per name
    for person in plan.teachers:
        if person.process_number not in by_process:
            wanting[_key(person.name)] += 1
    for person in plan.teachers:
        match = by_process.get(person.process_number)
        if match is None:
            same = unnumbered.get(_key(person.name), [])
            if len(same) == 1 and wanting[_key(person.name)] > 1:
                issues.append(
                    _issue(
                        "error",
                        "teacher_name_ambiguous",
                        DSD,
                        person.row,
                        "B",
                        f"Há várias linhas chamadas {person.name} e um professor da escola sem "
                        "número de processo. Preencha o número de processo em Equipa.",
                    )
                )
            elif len(same) == 1:
                match = same[0]
            elif len(same) > 1:
                issues.append(
                    _issue(
                        "error",
                        "teacher_name_ambiguous",
                        DSD,
                        person.row,
                        "B",
                        f"Há {len(same)} professores chamados {person.name} sem número de processo. "
                        "Preencha o número de processo em Equipa.",
                    )
                )
        found[person.process_number] = match
    return found, issues


def choose_subjects(
    state: SchoolState, resolved: Sequence[ResolvedClass]
) -> tuple[dict[str, StateSubject], list[BulkImportIssue]]:
    """One school subject per folded name, and one module per folded code (item 9).

    Duplicates are resolved by what the classes of the file already use; if that does not
    settle it, the file cannot be committed and the issue names the duplicate.
    """
    classes = {c.id: c for c in state.classes}
    used_subjects: set[int] = set()
    used_modules: set[int] = set()
    first_row: dict[str, int] = {}
    file_codes: dict[str, set[str]] = defaultdict(set)
    for file_class in resolved:
        for subject in file_class.subjects:
            first_row.setdefault(_key(subject.name), subject.modules[0].row)
            file_codes[_key(subject.name)].update(_key(m.code) for m in subject.modules)
        current = classes.get(file_class.class_id)
        for link in current.subjects if current else ():
            used_subjects.add(link.subject_id)
            used_modules.update(m.module_id for m in link.modules)
    by_key: dict[str, list[StateSubject]] = defaultdict(list)
    for subject in state.subjects:
        by_key[_key(subject.name)].append(subject)
    chosen: dict[str, StateSubject] = {}
    issues: list[BulkImportIssue] = []
    for key, candidates in by_key.items():
        pool = candidates
        if len(pool) > 1:
            pool = [c for c in candidates if c.id in used_subjects] or candidates
        if len(pool) > 1 and key in first_row:
            issues.append(
                _issue(
                    "error",
                    "subject_ambiguous",
                    MATRIX,
                    first_row[key],
                    "D",
                    f"A escola tem {len(pool)} disciplinas chamadas {pool[0].name}. "
                    "Arquive ou junte as repetidas antes de importar.",
                )
            )
        chosen[key] = _single_modules(
            pool[0], used_modules, first_row.get(key), file_codes.get(key, set()), issues
        )
    return chosen, issues


def _single_modules(
    subject: StateSubject,
    used: set[int],
    row: int | None,
    file_codes: set[str],
    issues: list[BulkImportIssue],
) -> StateSubject:
    """One module per code the file uses; modules without a code stay out of the matching."""
    by_code: dict[str, list[StateModule]] = defaultdict(list)
    for module in subject.modules:
        if module.code:
            by_code[_key(module.code)].append(module)
    dropped: set[int] = set()
    for code, modules in by_code.items():
        if len(modules) < 2:
            continue
        pool = [m for m in modules if m.id in used] or modules
        if len(pool) > 1 and row is not None and code in file_codes:
            issues.append(
                _issue(
                    "error",
                    "module_code_ambiguous",
                    MATRIX,
                    row,
                    "F",
                    f"A disciplina {subject.name} tem {len(pool)} módulos com o código {code}.",
                )
            )
        dropped.update(m.id for m in modules if m is not pool[0])
    return replace(subject, modules=tuple(m for m in subject.modules if m.id not in dropped))


def access_kept_issue(teacher: PlanTeacher) -> BulkImportIssue:
    return _issue(
        "warning",
        "teacher_access_kept",
        DSD,
        teacher.row,
        "V",
        f"{teacher.name} está inativo no ficheiro mas tem acesso à aplicação: fica como está.",
    )


def _teacher_changes(
    plan: SchoolPlan,
    found: Mapping[str, StateTeacher | None],
    issues: list[BulkImportIssue],
) -> list[PlanChange]:
    changes = []
    for teacher in plan.teachers:
        match = found.get(teacher.process_number)
        if match is None:
            changes.append(PlanChange("teacher_added", teacher=teacher.name))
            continue
        if not match.process_number:
            changes.append(
                PlanChange(
                    "teacher_updated",
                    teacher=teacher.name,
                    before=f"{match.name} (sem número)",
                    after=f"{teacher.name} ({teacher.process_number})",
                )
            )
        elif match.name != teacher.name:
            changes.append(
                PlanChange(
                    "teacher_updated", teacher=teacher.name, before=match.name, after=teacher.name
                )
            )
        if not teacher.active and match.active:
            if match.has_access:
                issues.append(access_kept_issue(teacher))
            else:
                changes.append(PlanChange("teacher_archived", teacher=teacher.name))
        elif teacher.active and not match.active:
            issues.append(
                _issue(
                    "warning",
                    "teacher_archived_in_school",
                    DSD,
                    teacher.row,
                    "V",
                    f"{teacher.name} está ativo no ficheiro mas arquivado na escola: fica como está.",
                )
            )
    return changes


def _compare_class_subject(
    file_class: ResolvedClass,
    file_subject: ResolvedSubject,
    state: SchoolState,
    state_subject: StateSubject,
    link: StateClassSubject,
    teacher_ids: Mapping[str, StateTeacher | None],
    names: Mapping[int, str],
    process_names: Mapping[str, str],
    issues: list[BulkImportIssue],
) -> list[PlanChange]:
    changes: list[PlanChange] = []
    catalogue = {_key(m.code or ""): m for m in state_subject.modules}
    selected = {m.module_id: m for m in link.modules}
    common: list[tuple[ResolvedModule, StateClassModule]] = []
    seen_ids = set()

    def at(kind: str, module: ResolvedModule, **values) -> PlanChange:
        return PlanChange(
            kind, file_class.code, file_subject.name, module.code, module.name, **values
        )

    for module in file_subject.modules:
        catalogue_module = catalogue.get(_key(module.code))
        current = selected.get(catalogue_module.id) if catalogue_module else None
        if current is None:
            changes.append(at("module_added", module))
            if catalogue_module and not module.unresolved:
                _check_given(file_class, module, catalogue_module.id, state, issues)
            continue
        seen_ids.add(current.module_id)
        common.append((module, current))
        if not module.unresolved and module.minutes != current.minutes:
            changes.append(
                at(
                    "hours_changed",
                    module,
                    before=_hours(current.minutes),
                    after=_hours(module.minutes),
                )
            )
            if module.minutes < current.minutes:
                _check_given(file_class, module, current.module_id, state, issues)
        wanted = teacher_ids.get(module.teacher_process) if module.teacher_process else None
        wanted_id = wanted.id if wanted else None
        if wanted_id != current.teacher_id or (module.teacher_process and wanted is None):
            changes.append(
                at(
                    "teacher_changed",
                    module,
                    teacher=process_names.get(module.teacher_process or ""),
                    before=names.get(current.teacher_id) if current.teacher_id else None,
                    after=process_names.get(module.teacher_process or ""),
                )
            )
    for module in link.modules:
        if module.module_id not in seen_ids:
            name = next((m for m in state_subject.modules if m.id == module.module_id), None)
            changes.append(
                PlanChange(
                    "module_removed",
                    file_class.code,
                    file_subject.name,
                    name.code if name else None,
                    name.name if name else None,
                )
            )
    changes += _order_changes(file_class, file_subject, common)
    return changes


def _catalogue_module(subject: StateSubject | None, module: ResolvedModule) -> StateModule | None:
    if subject is None:
        return None
    return next((m for m in subject.modules if _key(m.code or "") == _key(module.code)), None)


def _check_given(file_class, module, module_id, state, issues) -> None:
    """F1-I05: the hours cannot fall below what was given, plus what is still owed."""
    given = state.given_minutes.get((file_class.class_id, module_id), 0)
    debt = state.debt_minutes.get((file_class.class_id, module_id), 0)
    if module.minutes < given:
        code, floor, what = "module_hours_below_given", given, "dadas"
    elif module.minutes < given + debt:
        code, floor, what = "module_hours_below_debt", given + debt, "dadas e em dívida"
    else:
        return
    issues.append(
        _issue(
            "error",
            code,
            MATRIX,
            module.row,
            "G",
            f"O módulo {module.code} da turma {file_class.code} tem {_hours(module.minutes)} no ficheiro, "
            f"mas já tem {_hours(floor)} {what}.",
        )
    )


def _order_changes(file_class, file_subject, common) -> list[PlanChange]:
    """Compare the rank among the modules that exist in both, not the raw order numbers."""
    in_file = [module for module, _ in common]
    in_state = [module for module, _ in sorted(common, key=lambda pair: pair[1].order)]
    return [
        PlanChange(
            "order_changed",
            file_class.code,
            file_subject.name,
            module.code,
            module.name,
            before=str(in_state.index(module) + 1),
            after=str(rank + 1),
        )
        for rank, module in enumerate(in_file)
        if in_state[rank] is not module
    ]


def _components(pairs: Sequence[tuple[str, str]]) -> list[set[str]]:
    groups: list[set[str]] = []
    for left, right in pairs:
        joined = {left, right}
        for group in [g for g in groups if g & joined]:
            joined |= group
            groups.remove(group)
        groups.append(joined)
    return groups


def _file_groups(
    classes: Mapping[str, ResolvedClass], pairing: _Pairing, issues: list[BulkImportIssue]
) -> list[FileGroup]:
    """Pairs are per direction and groups per subject: merge them into connected class sets (item 5)."""
    pairs: dict[str, list[tuple[str, str]]] = defaultdict(list)
    zero: dict[tuple[str, str], set[str]] = defaultdict(set)
    names: dict[str, str] = {}
    for code, (partner, _source) in sorted(pairing.partners.items()):
        for subject in classes[code].subjects:
            joint = [m for m in subject.modules if m.joint_with]
            if joint:
                key = _key(subject.name)
                names[key] = subject.name
                pairs[key].append((code, partner))
                zero[(key, code)] |= {_key(m.code) for m in joint}
    groups = []
    for key, edges in pairs.items():
        for members in _components(edges):
            modules = set().union(*(zero[(key, c)] for c in members if (key, c) in zero))
            group = FileGroup(key, names[key], frozenset(members), frozenset(modules))
            if _joint_group_is_valid(group, classes, issues):
                groups.append(group)
    return groups


def _positions(file_class: ResolvedClass, key: str) -> dict[str, ResolvedModule]:
    subject = next(s for s in file_class.subjects if _key(s.name) == key)
    return {_key(m.code): m for m in subject.modules}


def _joint_group_is_valid(
    group: FileGroup, classes: Mapping[str, ResolvedClass], issues: list[BulkImportIssue]
) -> bool:
    """Every joint module exists in every class (item 5) and in the same relative order (W01, item 6)."""
    valid = True
    sequences: dict[str, list[str]] = {}
    for code in sorted(group.classes):
        modules = _positions(classes[code], group.subject)
        missing = sorted(group.modules - modules.keys())
        if missing:
            row = next(m.row for m in modules.values())
            issues.append(
                _issue(
                    "error",
                    "joint_module_not_shared",
                    MATRIX,
                    row,
                    "F",
                    f"O módulo {missing[0]} é conjunto, mas a turma {code} não o tem em {group.subject_name}.",
                )
            )
            valid = False
            continue
        sequences[code] = sorted(group.modules, key=lambda key, m=modules: m[key].position)
    reference = next(iter(sequences.values()), [])
    for code, sequence in sequences.items():
        if sequence != reference:
            modules = _positions(classes[code], group.subject)
            index = next(i for i, key in enumerate(sequence) if key != reference[i])
            issues.append(
                _issue(
                    "error",
                    "joint_module_order",
                    MATRIX,
                    modules[sequence[index]].row,
                    "F",
                    f"Os módulos conjuntos de {group.subject_name} têm ordens diferentes nas turmas "
                    f"{', '.join(sorted(group.classes))}.",
                )
            )
            valid = False
            break
    return valid and _joint_values_agree(group, classes, sequences, issues)


def _joint_values_agree(
    group: FileGroup,
    classes: Mapping[str, ResolvedClass],
    present: Mapping[str, object],
    issues: list[BulkImportIssue],
) -> bool:
    """One joint module has one duration and one teacher in every class of its group."""
    reference_code = next(iter(present), None)
    reference = _positions(classes[reference_code], group.subject) if reference_code else {}
    for code in present:
        modules = _positions(classes[code], group.subject)
        for key in sorted(group.modules, key=lambda k: modules[k].position):
            module, first = modules[key], reference[key]
            if (module.minutes, module.teacher_process) != (first.minutes, first.teacher_process):
                column = "G" if module.minutes != first.minutes else "H"
                issues.append(
                    _issue(
                        "error",
                        "joint_module_differs",
                        MATRIX,
                        module.row,
                        column,
                        f"O módulo conjunto {module.code} de {group.subject_name} tem horas ou "
                        f"docente diferentes nas turmas {', '.join(sorted(group.classes))}.",
                    )
                )
                return False
    return True


def _group_modules(group: StateJointGroup, subject: StateSubject) -> frozenset[str]:
    return frozenset(_key(m.code or "") for m in subject.modules if m.id in group.module_ids)


def _group_is_same(
    group: FileGroup,
    existing: Sequence[StateJointGroup],
    ids: set[int | None],
    in_file: set[int],
    subject: StateSubject | None,
) -> bool:
    """The school already has exactly this group: one group, no new class, the same modules."""
    here = {c for g in existing for c in g.class_ids}
    modules = frozenset().union(*(_group_modules(g, subject) for g in existing))
    return (
        len(existing) == 1
        and None not in ids
        and here & in_file == ids
        and modules == group.modules
    )


def _classes_keeping(
    group: StateJointGroup, subject: StateSubject | None, classes: Mapping[str, ResolvedClass]
) -> list[ResolvedClass]:
    """The file classes of a school group that still carry its subject."""
    key = _key(subject.name) if subject else None
    return [
        c
        for c in classes.values()
        if c.class_id in group.class_ids and any(_key(s.name) == key for s in c.subjects)
    ]


@dataclass(frozen=True)
class JointWrite:
    group: FileGroup
    reuse_id: int | None  # the school group to keep and rewrite
    drop_ids: tuple[int, ...]  # other school groups the file merges into it


def joint_writes(
    comparison: PlanComparison, state: SchoolState, chosen: Mapping[str, StateSubject]
) -> tuple[list[JointWrite], list[int]]:
    """What the writer does to joint groups: groups to write, and school groups the file ends.

    A school group is reused by at most one write; the others the file touches are dropped,
    unless another write reuses them.
    """
    classes = {c.code: c for c in comparison.classes}
    in_file = {c.class_id for c in classes.values() if c.class_id is not None}
    covered: set[int] = set()
    used: set[int] = set()
    pending: list[tuple[FileGroup, int | None, list[int]]] = []
    for group in comparison.joint_groups:
        subject = chosen.get(group.subject)
        ids = {classes[c].class_id for c in group.classes}
        existing = sorted(
            (
                g
                for g in state.joint_groups
                if subject and g.subject_id == subject.id and g.class_ids & ids
            ),
            key=lambda g: g.id,
        )
        covered.update(g.id for g in existing)
        if _group_is_same(group, existing, ids, in_file, subject):
            used.update(g.id for g in existing)
            continue
        reuse = next((g.id for g in existing if g.id not in used), None)
        if reuse is not None:
            used.add(reuse)
        pending.append((group, reuse, [g.id for g in existing if g.id != reuse]))
    writes = [
        JointWrite(group, reuse, tuple(i for i in others if i not in used))
        for group, reuse, others in pending
    ]
    ended = [g.id for g in state.joint_groups if g.id not in covered and g.class_ids & in_file]
    return writes, ended


def _differs_outside(
    group: FileGroup,
    classes: Mapping[str, ResolvedClass],
    state: SchoolState,
    subject: StateSubject,
    teacher_ids: Mapping[str, StateTeacher | None],
    outside: set[int],
) -> bool:
    """Would the file give a joint module other hours, teacher or order than a class it omits?"""
    in_file = _positions(classes[min(group.classes)], group.subject)
    ordered = sorted(group.modules, key=lambda key: in_file[key].position)
    catalogue = {_key(m.code or ""): m.id for m in subject.modules}
    for other in (c for c in state.classes if c.id in outside):
        link = next((s for s in other.subjects if s.subject_id == subject.id), None)
        if link is None:
            continue
        held = {m.module_id: m for m in link.modules}
        rows = [held.get(catalogue.get(key)) for key in ordered]
        if None in rows or [m.module_id for m in sorted(rows, key=lambda m: m.order)] != [
            m.module_id for m in rows
        ]:
            return True
        for key, row in zip(ordered, rows, strict=True):
            wanted = teacher_ids.get(in_file[key].teacher_process or "")
            if (in_file[key].minutes, wanted.id if wanted else None) != (
                row.minutes,
                row.teacher_id,
            ):
                return True
    return False


def _joint_changes(
    file_groups: Sequence[FileGroup],
    classes: Mapping[str, ResolvedClass],
    state: SchoolState,
    chosen: Mapping[str, StateSubject],
    teacher_ids: Mapping[str, StateTeacher | None],
    issues: list[BulkImportIssue],
) -> list[PlanChange]:
    """Compare every file group with what the school has, and every school group the file ends (item 4)."""
    changes: list[PlanChange] = []
    in_file = {c.class_id for c in classes.values() if c.class_id is not None}
    names = {c.id: c.name for c in state.classes}
    covered: set[int] = set()
    for group in file_groups:
        subject = chosen.get(group.subject)
        ids = {classes[c].class_id for c in group.classes}
        existing = [
            g
            for g in state.joint_groups
            if subject and g.subject_id == subject.id and g.class_ids & ids
        ]
        first = sorted(group.classes)[0]
        listing = ", ".join(sorted(group.classes))
        if not existing:
            changes.append(PlanChange("joint_added", first, group.subject_name, after=listing))
            continue
        covered.update(id(g) for g in existing)
        here = {c for g in existing for c in g.class_ids}
        if _group_is_same(group, existing, ids, in_file, subject):
            outside = here - in_file
            if outside and _differs_outside(group, classes, state, subject, teacher_ids, outside):
                issues.append(_outside_issue(classes, group, outside, names))
            continue
        before = ", ".join(sorted(names[c] for c in here))
        if here - in_file:
            issues.append(_outside_issue(classes, group, here - in_file, names))
        else:
            changes.append(
                PlanChange("joint_changed", first, group.subject_name, before=before, after=listing)
            )
    subjects = {s.id: s for s in state.subjects}
    for existing_group in state.joint_groups:
        if id(existing_group) in covered or not existing_group.class_ids & in_file:
            continue
        subject = subjects[existing_group.subject_id]
        first = min(
            _classes_keeping(existing_group, subject, classes)
            or [c for c in classes.values() if c.class_id in existing_group.class_ids],
            key=lambda c: c.code,
        )
        if existing_group.class_ids - in_file:
            issues.append(
                _outside_issue(classes, None, existing_group.class_ids - in_file, names, first)
            )
        else:
            changes.append(
                PlanChange(
                    "joint_changed",
                    first.code,
                    subject.name,
                    before=", ".join(sorted(names[c] for c in existing_group.class_ids)),
                    after=None,
                )
            )
    return changes


def _outside_issue(classes, group, outside, names, first=None) -> BulkImportIssue:
    shown = ", ".join(sorted(names[c] for c in outside))
    code = sorted(group.classes)[0] if group else first.code
    row = next(iter(classes[code].subjects)).modules[0].row
    return _issue(
        "error",
        "joint_group_outside_file",
        MATRIX,
        row,
        "G",
        f"A aula conjunta da turma {code} inclui turmas que não estão no ficheiro ({shown}) "
        "e o ficheiro pede valores diferentes. Inclua essas turmas ou altere a aula conjunta na aplicação.",
    )


def _changes_for_classes(
    resolved: Sequence[ResolvedClass],
    state: SchoolState,
    issues: list[BulkImportIssue],
    chosen: Mapping[str, StateSubject],
    teacher_ids: Mapping[str, StateTeacher | None],
    process_names: Mapping[str, str],
) -> list[PlanChange]:
    classes_by_id = {c.id: c for c in state.classes}
    names = {t.id: t.name for t in state.teachers}
    by_id = {s.id: s for s in state.subjects}
    changes: list[PlanChange] = []
    for file_class in resolved:
        existing = classes_by_id.get(file_class.class_id)
        if existing is None:
            changes.append(PlanChange("class_added", file_class.code))
            existing_links: dict[int, StateClassSubject] = {}
        else:
            existing_links = {link.subject_id: link for link in existing.subjects}
            if existing.grade != file_class.grade:
                issues.append(
                    _issue(
                        "warning",
                        "class_grade_differs",
                        MATRIX,
                        file_class.subjects[0].modules[0].row,
                        "B",
                        f"A turma {file_class.code} está no {existing.grade}.º ano na escola "
                        f"e no {file_class.grade}.º ano no ficheiro: fica como está.",
                    )
                )
            if existing.external_code != file_class.code:
                changes.append(
                    PlanChange(
                        "code_changed",
                        file_class.code,
                        before=existing.external_code,
                        after=file_class.code,
                    )
                )
        listed: set[int] = set()
        for file_subject in file_class.subjects:
            state_subject = chosen.get(_key(file_subject.name))
            link = existing_links.get(state_subject.id) if state_subject else None
            if link is not None:
                listed.add(link.subject_id)
                changes += _compare_class_subject(
                    file_class,
                    file_subject,
                    state,
                    state_subject,
                    link,
                    teacher_ids,
                    names,
                    process_names,
                    issues,
                )
                continue
            changes.append(PlanChange("class_subject_added", file_class.code, file_subject.name))
            for module in file_subject.modules:
                kept = _catalogue_module(state_subject, module)
                if kept and not module.unresolved:
                    _check_given(file_class, module, kept.id, state, issues)
            changes += [
                PlanChange("module_added", file_class.code, file_subject.name, m.code, m.name)
                for m in file_subject.modules
            ]
        changes += [
            PlanChange("class_subject_removed", file_class.code, by_id[link.subject_id].name)
            for link in existing_links.values()
            if link.subject_id not in listed
        ]
    return changes


def _subject_changes(
    resolved: Sequence[ResolvedClass], chosen: Mapping[str, StateSubject]
) -> list[PlanChange]:
    changes, seen = [], set()
    for file_class in resolved:
        for subject in file_class.subjects:
            key = _key(subject.name)
            if key in seen:
                continue
            seen.add(key)
            known = chosen.get(key)
            if known is None:
                changes.append(
                    PlanChange("subject_added", subject=subject.name, after=subject.abbreviation)
                )
            elif subject.abbreviation and known.external_code != subject.abbreviation:
                changes.append(
                    PlanChange(
                        "code_changed",
                        subject=subject.name,
                        before=known.external_code,
                        after=subject.abbreviation,
                    )
                )
    return changes


def _count(changes: Sequence[PlanChange]) -> dict[str, int]:
    counts: dict[str, int] = defaultdict(int)
    for change in changes:
        counts[change.kind] += 1
    return dict(counts)


def _questions_and_new_classes(
    resolved: Sequence[ResolvedClass], answers: PlanAnswers
) -> tuple[list[PlanQuestion], list[PlanNewClass]]:
    questions, new_classes = [], []
    for file_class in resolved:
        if file_class.class_id is not None:
            continue
        if file_class.size is None:
            questions.append(PlanQuestion("class_size", file_class.code))
        modules = [m for s in file_class.subjects for m in s.modules]
        new_classes.append(
            PlanNewClass(
                file_class.code,
                file_class.course,
                file_class.grade,
                file_class.size,
                len(modules),
                sum(m.minutes for m in modules),
            )
        )
    return questions, new_classes


@dataclass(frozen=True)
class _Prepared:
    classes: dict[str, list[PlanModule]]
    pairing: _Pairing
    resolved: tuple[ResolvedClass, ...]
    chosen: dict[str, StateSubject]
    teachers: dict[str, StateTeacher | None]
    issues: list[BulkImportIssue]


def _prepare(plan: SchoolPlan, state: SchoolState, answers: PlanAnswers) -> _Prepared:
    classes = _group_by_class(plan)
    pairing = _find_partners(classes, state, answers)
    abbreviations = {_key(a.subject): a.abbreviation for a in plan.abbreviations}
    resolved = _resolve_classes(classes, pairing, state, answers, abbreviations)
    chosen, issues = choose_subjects(state, resolved)
    teachers, teacher_issues = resolve_teachers(plan, state)
    return _Prepared(classes, pairing, resolved, chosen, teachers, [*issues, *teacher_issues])


def floor_candidates(
    plan: SchoolPlan, state: SchoolState, answers: PlanAnswers
) -> list[tuple[int, int, int]]:
    """(class, subject, module) where the file gives fewer minutes than the school has, or adds a
    catalogue module the class may already have given (F1-I05).

    Only these need the given and owed minutes, so the service reads them for these alone.
    """
    prepared = _prepare(plan, state, answers)
    classes = {c.id: c for c in state.classes}
    found = []
    for file_class in prepared.resolved:
        current = classes.get(file_class.class_id)
        links = {link.subject_id: link for link in current.subjects} if current else {}
        for file_subject in file_class.subjects:
            subject = prepared.chosen.get(_key(file_subject.name))
            link = links.get(subject.id) if subject else None
            if subject is None or current is None:
                continue
            selected = {m.module_id: m for m in link.modules} if link else {}
            for module in file_subject.modules:
                kept = _catalogue_module(subject, module)
                if kept is None or module.unresolved:
                    continue
                row = selected.get(kept.id)
                if row is None or module.minutes < row.minutes:
                    found.append((file_class.class_id, subject.id, kept.id))
    return found


def plan_counts(plan: SchoolPlan) -> dict[str, int]:
    """Totals that come from the file alone (used when the file has errors)."""
    return {
        "teachers": len(plan.teachers),
        "active_teachers": sum(t.active for t in plan.teachers),
        "classes": len({m.class_code for m in plan.modules}),
        "class_modules": len(plan.modules),
        "joint_pairs": 0,
        "teacher_minutes": sum(m.minutes for m in plan.modules if m.teacher_process),
        "class_minutes": sum(m.minutes for m in plan.modules),
    }


def compare_school_plan(
    plan: SchoolPlan, state: SchoolState, answers: PlanAnswers
) -> PlanComparison:
    issues: list[BulkImportIssue] = []
    if state.school_year_start is None:
        issues.append(
            _issue(
                "error",
                "school_year_required",
                "Ano letivo",
                None,
                None,
                "Configure o ano letivo em /config antes de importar o plano da escola.",
            )
        )
    prepared = _prepare(plan, state, answers)
    pairing, resolved, chosen = prepared.pairing, prepared.resolved, prepared.chosen
    issues += prepared.issues
    process_names = {t.process_number: t.name for t in plan.teachers}
    changes = _teacher_changes(plan, prepared.teachers, issues)
    changes += _subject_changes(resolved, chosen)
    changes += _changes_for_classes(
        resolved, state, issues, chosen, prepared.teachers, process_names
    )
    by_code = {c.code: c for c in resolved}
    file_groups = _file_groups(by_code, pairing, issues)
    changes += _joint_changes(file_groups, by_code, state, chosen, prepared.teachers, issues)
    questions, new_classes = _questions_and_new_classes(resolved, answers)
    questions += pairing.questions
    issues += pairing.issues
    pairs = tuple(
        PlanJointPair(
            code,
            partner,
            sum(1 for s in by_code[code].subjects if any(m.joint_with for m in s.modules)),
            sum(1 for s in by_code[code].subjects for m in s.modules if m.joint_with),
            source,
        )
        for code, (partner, source) in sorted(pairing.partners.items())
    )
    counts = {
        **plan_counts(plan),
        "classes": len(resolved),
        "joint_pairs": len(pairs),
        "class_minutes": sum(m.minutes for c in resolved for s in c.subjects for m in s.modules),
    }
    has_errors = any(i.severity == "error" for i in issues)
    new_codes = {c.class_code for c in new_classes}
    listed = tuple(
        c
        for c in changes
        if c.kind in TEACHER_KINDS or (c.class_code and c.class_code not in new_codes)
    )
    return PlanComparison(
        tuple(resolved),
        tuple(changes),
        listed,
        tuple(new_classes),
        pairs,
        tuple(questions),
        tuple(issues),
        counts,
        _count(changes),
        not has_errors and not questions,
        tuple(file_groups),
    )
