"""Pure comparison of the school plan file with the current school (F1-D17..D23, W01..W18).

The service loads ``SchoolState`` with set-based queries; this module decides what changes, what
must be asked and what is refused. No SQLAlchemy, no framework. Module values in the state are
the effective ones (own value, else link teacher, catalogue hours, catalogue order).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from app.services.bulk_import_policy import BulkImportIssue
from app.services.school_plan_policy import (
    DSD,
    MATRIX,
    PlanModule,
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
        subjects: dict[str, list[ResolvedModule]] = defaultdict(list)
        for module in rows:
            minutes, joint_with = module.minutes, None
            if module.minutes == 0 and partner:
                joint_with = partner
                minutes = next(
                    (m.minutes for m in classes[partner] if _module_key(m) == _module_key(module)),
                    0,
                )
            subjects[module.subject].append(
                ResolvedModule(
                    module.row,
                    module.code,
                    module.name,
                    minutes,
                    len(subjects[module.subject]),
                    module.teacher_process,
                    joint_with,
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
                    ResolvedSubject(n, abbreviations.get(_key(n)), tuple(ms))
                    for n, ms in subjects.items()
                ),
            )
        )
    return tuple(resolved)


def _teacher_changes(
    plan: SchoolPlan, state: SchoolState, issues: list[BulkImportIssue]
) -> list[PlanChange]:
    existing = {t.process_number: t for t in state.teachers if t.process_number}
    changes = []
    for teacher in plan.teachers:
        found = existing.get(teacher.process_number)
        if found is None:
            changes.append(PlanChange("teacher_added", teacher=teacher.name))
            continue
        if found.name != teacher.name:
            changes.append(
                PlanChange(
                    "teacher_updated", teacher=teacher.name, before=found.name, after=teacher.name
                )
            )
        if not teacher.active and found.active:
            if found.has_access:
                issues.append(
                    _issue(
                        "warning",
                        "teacher_access_kept",
                        DSD,
                        teacher.row,
                        "V",
                        f"{teacher.name} está inativo no ficheiro mas tem acesso à aplicação: fica como está.",
                    )
                )
            else:
                changes.append(PlanChange("teacher_archived", teacher=teacher.name))
    return changes


def _compare_class_subject(
    file_class: ResolvedClass,
    file_subject: ResolvedSubject,
    state: SchoolState,
    state_subject: StateSubject,
    link: StateClassSubject,
    teacher_names: Mapping[int, str],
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
            continue
        seen_ids.add(current.module_id)
        common.append((module, current))
        if module.minutes != current.minutes:
            changes.append(
                at(
                    "hours_changed",
                    module,
                    before=_hours(current.minutes),
                    after=_hours(module.minutes),
                )
            )
        _check_given(file_class, module, current, state, issues)
        wanted = process_names.get(module.teacher_process or "")
        has = teacher_names.get(current.teacher_id) if current.teacher_id is not None else None
        if wanted != has:
            changes.append(at("teacher_changed", module, teacher=wanted, before=has, after=wanted))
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


def _check_given(file_class, module, current, state, issues) -> None:
    given = state.given_minutes.get((file_class.class_id, current.module_id), 0)
    debt = state.debt_minutes.get((file_class.class_id, current.module_id), 0)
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


def _joint_changes(
    classes: Mapping[str, ResolvedClass],
    pairing: _Pairing,
    state: SchoolState,
    subjects: Mapping[str, StateSubject],
) -> list[PlanChange]:
    changes = []
    for code, (partner, _source) in sorted(pairing.partners.items()):
        file_class, other = classes[code], classes[partner]
        for subject in file_class.subjects:
            zero = [m for m in subject.modules if m.joint_with]
            if not zero:
                continue
            state_subject = subjects.get(_key(subject.name))
            if file_class.class_id is None or other.class_id is None or state_subject is None:
                changes.append(
                    PlanChange("joint_added", code, subject.name, before=None, after=partner)
                )
                continue
            wanted = {
                m.id
                for m in state_subject.modules
                if _key(m.code or "") in {_key(z.code) for z in zero}
            }
            group = next(
                (
                    g
                    for g in state.joint_groups
                    if g.subject_id == state_subject.id
                    and {file_class.class_id, other.class_id} <= g.class_ids
                ),
                None,
            )
            if group is None:
                changes.append(
                    PlanChange("joint_added", code, subject.name, before=None, after=partner)
                )
            elif group.module_ids != wanted:
                changes.append(
                    PlanChange("joint_changed", code, subject.name, before=partner, after=partner)
                )
    return changes


def _changes_for_classes(
    resolved: Sequence[ResolvedClass],
    state: SchoolState,
    issues: list[BulkImportIssue],
    new_subjects: set[str],
) -> list[PlanChange]:
    subjects = {_key(s.name): s for s in state.subjects}
    classes_by_id = {c.id: c for c in state.classes}
    names = {t.id: t.name for t in state.teachers}
    process_names = {t.process_number: t.name for t in state.teachers if t.process_number}
    changes: list[PlanChange] = []
    for file_class in resolved:
        existing = classes_by_id.get(file_class.class_id)
        if existing is None:
            changes.append(PlanChange("class_added", file_class.code))
            existing_links: dict[int, StateClassSubject] = {}
        else:
            existing_links = {link.subject_id: link for link in existing.subjects}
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
            state_subject = subjects.get(_key(file_subject.name))
            if state_subject is None:
                new_subjects.add(_key(file_subject.name))
            link = existing_links.get(state_subject.id) if state_subject else None
            if link is not None:
                listed.add(link.subject_id)
                changes += _compare_class_subject(
                    file_class,
                    file_subject,
                    state,
                    state_subject,
                    link,
                    names,
                    process_names,
                    issues,
                )
                continue
            changes.append(PlanChange("class_subject_added", file_class.code, file_subject.name))
            changes += [
                PlanChange("module_added", file_class.code, file_subject.name, m.code, m.name)
                for m in file_subject.modules
            ]
        by_id = {s.id: s for s in state.subjects}
        changes += [
            PlanChange("class_subject_removed", file_class.code, by_id[link.subject_id].name)
            for link in existing_links.values()
            if link.subject_id not in listed
        ]
    return changes


def _subject_changes(resolved: Sequence[ResolvedClass], state: SchoolState) -> list[PlanChange]:
    subjects = {_key(s.name): s for s in state.subjects}
    changes, seen = [], set()
    for file_class in resolved:
        for subject in file_class.subjects:
            key = _key(subject.name)
            if key in seen:
                continue
            seen.add(key)
            known = subjects.get(key)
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
    classes = _group_by_class(plan)
    pairing = _find_partners(classes, state, answers)
    abbreviations = {_key(a.subject): a.abbreviation for a in plan.abbreviations}
    resolved = _resolve_classes(classes, pairing, state, answers, abbreviations)
    new_subjects: set[str] = set()
    changes = _teacher_changes(plan, state, issues)
    changes += _subject_changes(resolved, state)
    changes += _changes_for_classes(resolved, state, issues, new_subjects)
    by_code = {c.code: c for c in resolved}
    changes += _joint_changes(by_code, pairing, state, {_key(s.name): s for s in state.subjects})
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
        "teachers": len(plan.teachers),
        "active_teachers": sum(t.active for t in plan.teachers),
        "classes": len(resolved),
        "class_modules": len(plan.modules),
        "joint_pairs": len(pairs),
        "teacher_minutes": sum(m.minutes for m in plan.modules if m.teacher_process),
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
    )
