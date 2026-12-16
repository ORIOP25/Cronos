from dataclasses import replace

from app.services.school_plan_diff_policy import (
    FileGroup,
    PlanAnswers,
    PlanComparison,
    ResolvedClass,
    ResolvedModule,
    ResolvedSubject,
    SchoolState,
    StateClass,
    StateClassModule,
    StateClassSubject,
    StateJointGroup,
    StateModule,
    StateSubject,
    StateTeacher,
    _joint_group_is_valid,
    compare_school_plan,
    floor_candidates,
    joint_writes,
)
from app.services.school_plan_policy import PlanTeacher, parse_school_plan
from tests._support.school_workbooks import school_plan_sheets

NO_ANSWERS = PlanAnswers({}, {})


def _plan(**options):
    parsed = parse_school_plan(school_plan_sheets(**options))
    assert not [i for i in parsed.issues if i.severity == "error"]
    return parsed.plan


def _key(text):
    return text.casefold()


def state_from(plan, *, has_access=False, year=2026) -> SchoolState:
    """A school that already holds exactly what the plan says."""
    teachers = tuple(
        StateTeacher(index, t.process_number, t.name, t.active, has_access)
        for index, t in enumerate(plan.teachers, start=1)
    )
    teacher_id = {t.process_number: t.id for t in teachers}
    hours = {(m.subject, m.code): m.minutes for m in plan.modules if m.minutes}
    codes = {a.subject: a.abbreviation for a in plan.abbreviations}
    subjects: dict[str, StateSubject] = {}
    for module in plan.modules:
        subject = subjects.setdefault(
            module.subject,
            StateSubject(len(subjects) + 1, module.subject, codes.get(module.subject), ()),
        )
        if all(m.code != module.code for m in subject.modules):
            added = StateModule(
                len(subject.modules) + 1 + 100 * subject.id,
                module.code,
                module.name,
                hours[(module.subject, module.code)],
                len(subject.modules),
            )
            subjects[module.subject] = replace(subject, modules=(*subject.modules, added))
    classes = []
    for class_id, code in enumerate(dict.fromkeys(m.class_code for m in plan.modules), start=1):
        rows = [m for m in plan.modules if m.class_code == code]
        links = []
        for name in dict.fromkeys(m.subject for m in rows):
            catalogue = {m.code: m for m in subjects[name].modules}
            modules = tuple(
                StateClassModule(
                    catalogue[m.code].id,
                    teacher_id.get(m.teacher_process),
                    hours[(m.subject, m.code)],
                    position,
                )
                for position, m in enumerate(r for r in rows if r.subject == name)
            )
            links.append(StateClassSubject(subjects[name].id, None, modules))
        classes.append(StateClass(class_id, code, code, rows[0].grade, 25, tuple(links)))
    by_name = {c.name: c for c in classes}
    groups = []
    for module in plan.modules:
        if module.minutes:
            continue
        partner = next(
            m
            for m in plan.modules
            if m.class_code != module.class_code
            and m.grade == module.grade
            and (m.subject, m.code) == (module.subject, module.code)
            and m.minutes
        )
        subject = subjects[module.subject]
        groups.append(
            StateJointGroup(
                subject.id,
                frozenset({by_name[module.class_code].id, by_name[partner.class_code].id}),
                frozenset(m.id for m in subject.modules if m.code == module.code),
            )
        )
    merged = {}
    for g in groups:
        key = (g.subject_id, g.class_ids)
        merged[key] = (
            replace(g, module_ids=g.module_ids | merged[key].module_ids) if key in merged else g
        )
    return SchoolState(
        year, teachers, tuple(subjects.values()), tuple(classes), tuple(merged.values()), {}, {}
    )


def _compare(plan, state, answers=NO_ANSWERS):
    return compare_school_plan(plan, state, answers)


def _codes(result, severity="error"):
    return [i.code for i in result.issues if i.severity == severity]


def test_empty_school_adds_everything_and_asks_for_the_class_sizes():
    plan = _plan(classes=2, teachers=3)
    empty = SchoolState(2026, (), (), (), (), {}, {})
    result = _compare(plan, empty)
    assert result.change_counts["teacher_added"] == 3
    assert result.change_counts["class_added"] == 2
    assert [q.kind for q in result.questions] == ["class_size", "class_size"]
    assert [c.class_code for c in result.new_classes] == ["10ABC-G00", "10ABC-G01"]
    assert not result.can_commit
    answered = _compare(plan, empty, PlanAnswers({"10ABC-G00": 20, "10ABC-G01": 22}, {}))
    assert answered.can_commit and answered.questions == ()
    assert [c.size for c in answered.new_classes] == [20, 22]
    assert not [c for c in answered.listed if c.class_code]  # new classes are only summarised


def test_a_school_that_already_holds_the_plan_has_no_changes():
    plan = _plan(classes=4, joint_pairs=1)
    result = _compare(plan, state_from(plan))
    assert result.change_counts == {}
    assert result.listed == ()
    assert result.can_commit


def test_changed_hours_are_listed_with_both_values():
    plan = _plan()
    state = state_from(plan)
    changed = replace(
        plan,
        modules=(replace(plan.modules[0], minutes=plan.modules[0].minutes + 30), *plan.modules[1:]),
    )
    result = _compare(changed, state)
    assert result.change_counts == {"hours_changed": 1}
    [change] = result.listed
    assert (change.class_code, change.before, change.after) == ("10ABC-G00", "6 h", "6.5 h")


def test_an_inherited_value_equals_the_same_explicit_value():
    plan = _plan()
    state = state_from(plan)
    assert _compare(plan, state).change_counts == {}


def test_changed_teacher_is_listed():
    plan = _plan()
    state = state_from(plan)
    other = plan.teachers[1]
    changed = replace(
        plan,
        modules=(
            replace(plan.modules[0], teacher_process=other.process_number, teacher_name=other.name),
            *plan.modules[1:],
        ),
    )
    result = _compare(changed, state)
    assert result.change_counts == {"teacher_changed": 1}


def test_removed_and_added_modules_in_a_class_are_listed():
    plan = _plan()
    state = state_from(plan)
    dropped = replace(plan, modules=plan.modules[1:])
    assert _compare(dropped, state).change_counts == {"module_removed": 1}
    extra = replace(plan.modules[0], code="999", row=99)
    added = replace(plan, modules=(*plan.modules, extra))
    assert _compare(added, state).change_counts == {"module_added": 1}


def test_a_subject_of_a_listed_class_that_is_not_in_the_file_is_removed_from_that_class_only():
    plan = _plan(classes=2)
    state = state_from(plan)
    first_subject = plan.modules[0].subject
    kept = replace(
        plan,
        modules=tuple(
            m
            for m in plan.modules
            if not (m.class_code == "10ABC-G00" and m.subject == first_subject)
        ),
    )
    result = _compare(kept, state)
    assert result.change_counts == {"class_subject_removed": 1}
    assert result.listed[0].class_code == "10ABC-G00"


def test_classes_and_teachers_missing_from_the_file_do_not_change():
    plan = _plan(classes=2)
    state = state_from(plan)
    smaller = replace(plan, modules=tuple(m for m in plan.modules if m.class_code == "10ABC-G00"))
    assert _compare(smaller, state).change_counts == {}


def test_swapped_order_is_listed():
    plan = _plan()
    state = state_from(plan)
    subject = plan.modules[0].subject
    rows = [m for m in plan.modules if m.class_code == "10ABC-G00" and m.subject == subject]
    swapped = replace(
        plan, modules=(rows[1], rows[0], *[m for m in plan.modules if m not in rows[:2]])
    )
    result = _compare(swapped, state)
    assert result.change_counts == {"order_changed": 2}


def test_new_teacher_updated_name_and_archived_teacher():
    plan = _plan(teachers=3, inactive_teachers=1)
    state = state_from(plan)
    renamed_state = replace(
        state, teachers=(replace(state.teachers[0], name="Outro Nome"), *state.teachers[1:])
    )
    assert _compare(plan, renamed_state).change_counts == {"teacher_updated": 1}
    active_state = replace(
        state, teachers=(*state.teachers[:2], replace(state.teachers[2], active=True))
    )
    result = _compare(plan, active_state)
    assert result.change_counts == {"teacher_archived": 1}
    with_access = state_from(plan, has_access=True)
    with_access = replace(
        with_access,
        teachers=(*with_access.teachers[:2], replace(with_access.teachers[2], active=True)),
    )
    kept = _compare(plan, with_access)
    assert kept.change_counts == {}
    assert _codes(kept, "warning") == ["teacher_access_kept"]


def test_joint_pair_is_deduced_and_the_zero_module_takes_the_hours_of_the_partner():
    plan = _plan(classes=2, joint_pairs=1)
    empty = SchoolState(2026, (), (), (), (), {}, {})
    result = _compare(plan, empty, PlanAnswers({"10ABC-G00": 20, "10ABC-G01": 20}, {}))
    [pair] = result.joint_pairs
    assert (pair.class_code, pair.partner_code, pair.source) == (
        "10ABC-G01",
        "10ABC-G00",
        "deduced",
    )
    assert pair.subject_count == 1 and pair.module_count == 2
    by_class = {c.class_code: c.required_minutes for c in result.new_classes}
    assert by_class["10ABC-G00"] == by_class["10ABC-G01"] > 0
    assert result.can_commit


def _with_second_candidate(plan):
    extra = tuple(
        replace(m, class_code="10ABC-G09", course="ABC", row=m.row + 500)
        for m in plan.modules
        if m.class_code == "10ABC-G00"
    )
    return replace(plan, modules=(*plan.modules, *extra))


def test_f1_r12_two_possible_partners_ask_and_do_not_commit():
    plan = _with_second_candidate(_plan(classes=2, joint_pairs=1))
    state = replace(state_from(plan), joint_groups=())
    result = _compare(plan, state)
    [question] = [q for q in result.questions if q.kind == "joint_partner"]
    assert question.class_code == "10ABC-G01"
    assert sorted(question.candidates) == ["10ABC-G00", "10ABC-G09"]
    assert not result.can_commit
    assert _codes(result) == []


def test_an_answer_picks_the_partner_and_a_wrong_answer_is_an_error():
    plan = _with_second_candidate(_plan(classes=2, joint_pairs=1))
    state = replace(state_from(plan), joint_groups=())
    good = _compare(plan, state, PlanAnswers({}, {"10ABC-G01": "10ABC-G09"}))
    assert good.can_commit and good.joint_pairs[0].source == "answered"
    assert good.joint_pairs[0].partner_code == "10ABC-G09"
    bad = _compare(plan, state, PlanAnswers({}, {"10ABC-G01": "10ABC-G05"}))
    assert "joint_partner_invalid" in _codes(bad) and not bad.can_commit


def test_an_existing_joint_group_decides_between_two_candidates():
    plan = _with_second_candidate(_plan(classes=2, joint_pairs=1))
    state = state_from(plan)
    ids = {c.name: c for c in state.classes}
    subject = plan.modules[0].subject
    group = StateJointGroup(
        next(s.id for s in state.subjects if s.name == subject),
        frozenset({ids["10ABC-G01"].id, ids["10ABC-G09"].id}),
        frozenset(),
    )
    result = _compare(plan, replace(state, joint_groups=(group,)))
    assert result.questions == () and result.joint_pairs[0].source == "existing"
    assert result.joint_pairs[0].partner_code == "10ABC-G09"


def test_no_partner_is_an_error_on_the_first_zero_row_that_says_what_was_looked_for():
    plan = _plan(classes=2, joint_pairs=1)
    lonely = replace(plan, modules=tuple(m for m in plan.modules if m.class_code == "10ABC-G01"))
    result = _compare(
        lonely, SchoolState(2026, (), (), (), (), {}, {}), PlanAnswers({"10ABC-G01": 20}, {})
    )
    [issue] = [i for i in result.issues if i.code == "joint_partner_not_found"]
    first_zero = next(m for m in lonely.modules if m.minutes == 0)
    assert (issue.line, issue.field) == (first_zero.row, f"G{first_zero.row}")
    assert "10" in issue.message


def test_without_an_active_school_year_nothing_can_be_committed():
    plan = _plan()
    result = _compare(plan, replace(state_from(plan), school_year_start=None))
    assert "school_year_required" in _codes(result) and not result.can_commit


def test_new_subject_and_codes_are_counted():
    plan = _plan()
    state = state_from(plan)
    with_codes = replace(
        plan, abbreviations=(type(plan.abbreviations[0])(2, plan.modules[0].subject, "NEW1"),)
    )
    assert _compare(with_codes, state).change_counts == {"code_changed": 1}
    gone = state.subjects[0].id
    classes = tuple(
        replace(c, subjects=tuple(k for k in c.subjects if k.subject_id != gone))
        for c in state.classes
    )
    renamed = replace(state, subjects=state.subjects[1:], classes=classes, joint_groups=())
    assert _compare(plan, renamed).change_counts["subject_added"] == 1


def _with_given(state, given=0, debt=0):
    module = state.classes[0].subjects[0].modules[0]
    key = (state.classes[0].id, module.module_id)
    return replace(state, given_minutes={key: given}, debt_minutes={key: debt})


def _reduced(plan, minutes):
    return replace(plan, modules=(replace(plan.modules[0], minutes=minutes), *plan.modules[1:]))


def test_the_floor_is_only_checked_when_the_hours_go_down():
    plan = _plan()
    state = _with_given(state_from(plan), given=400)  # more than the 6 h of the module
    assert _compare(plan, state).issues == ()  # unchanged hours: F1-I05 is about reductions
    assert floor_candidates(plan, state, NO_ANSWERS) == []
    reduced = _reduced(plan, 300)
    module = state.classes[0].subjects[0].modules[0]
    assert floor_candidates(reduced, state, NO_ANSWERS) == [
        (state.classes[0].id, state.classes[0].subjects[0].subject_id, module.module_id)
    ]
    result = _compare(reduced, state)
    [issue] = [i for i in result.issues if i.code == "module_hours_below_given"]
    assert issue.field == "G2" and "5 h" in issue.message and "6.66667 h" in issue.message
    assert not result.can_commit


def test_a_reduction_below_given_plus_debt_is_refused_with_both_values():
    plan = _plan()
    state = _with_given(state_from(plan), given=100, debt=300)
    result = _compare(_reduced(plan, 300), state)
    assert _codes(result) == ["module_hours_below_debt"]
    assert _codes(_compare(_reduced(plan, 400), state)) == []


def test_a_zero_module_without_a_partner_is_not_compared_as_zero_hours():
    plan = _plan(classes=1)
    state = state_from(plan)
    zero = _reduced(plan, 0)
    state = _with_given(state, given=400)
    result = _compare(zero, state)
    assert "hours_changed" not in result.change_counts
    assert _codes(result) == ["joint_partner_not_found"]
    assert floor_candidates(zero, state, NO_ANSWERS) == []


def test_teachers_are_compared_by_identity_and_a_new_teacher_is_named():
    plan = _plan(teachers=3)
    state = state_from(plan)
    renamed = replace(
        plan, teachers=(replace(plan.teachers[0], name="Outro Nome"), *plan.teachers[1:])
    )
    assert _compare(renamed, state).change_counts == {"teacher_updated": 1}
    newcomer = PlanTeacher(900, "99999", "Professor Novo", 0, True)
    moved = replace(
        plan,
        teachers=(*plan.teachers, newcomer),
        modules=(replace(plan.modules[0], teacher_process="99999"), *plan.modules[1:]),
    )
    result = _compare(moved, state)
    [change] = [c for c in result.listed if c.kind == "teacher_changed"]
    assert change.after == "Professor Novo" and result.change_counts["teacher_added"] == 1


def test_a_teacher_without_a_process_number_is_matched_by_a_unique_name():
    plan = _plan(teachers=3)
    state = state_from(plan)
    nameless = replace(state.teachers[0], process_number=None)
    result = _compare(plan, replace(state, teachers=(nameless, *state.teachers[1:])))
    assert result.change_counts == {"teacher_updated": 1}
    twin = replace(state.teachers[1], id=77, process_number=None, name=nameless.name.upper())
    both = replace(state, teachers=(nameless, twin, *state.teachers[2:]))
    ambiguous = _compare(plan, both)
    assert "teacher_name_ambiguous" in _codes(ambiguous) and not ambiguous.can_commit


def test_an_active_teacher_in_the_file_who_is_archived_in_the_school_is_a_warning():
    plan = _plan(teachers=3)
    state = state_from(plan)
    archived = replace(
        state, teachers=(replace(state.teachers[0], active=False), *state.teachers[1:])
    )
    result = _compare(plan, archived)
    assert result.change_counts == {} and _codes(result, "warning") == [
        "teacher_archived_in_school"
    ]


def test_a_class_in_another_grade_is_a_warning():
    plan = _plan()
    state = state_from(plan)
    moved = replace(state, classes=(replace(state.classes[0], grade=11), *state.classes[1:]))
    assert _codes(_compare(plan, moved), "warning") == ["class_grade_differs"]


def test_subjects_that_differ_only_in_case_are_one_subject():
    plan = _plan(classes=1)
    renamed = replace(
        plan,
        modules=(
            replace(plan.modules[0], subject=plan.modules[0].subject.upper()),
            *plan.modules[1:],
        ),
    )
    result = _compare(renamed, state_from(plan))
    assert len(result.classes[0].subjects) == len({m.subject.casefold() for m in plan.modules})
    assert result.change_counts == {}


def test_duplicate_subjects_are_settled_by_what_the_class_uses_or_refused():
    plan = _plan(classes=1)
    state = state_from(plan)
    twin = replace(state.subjects[0], id=999)
    settled = _compare(
        plan, replace(state, subjects=(state.subjects[0], twin, *state.subjects[1:]))
    )
    assert settled.change_counts == {} and settled.can_commit
    unused = replace(state, classes=())
    refused = _compare(
        plan, replace(unused, subjects=(state.subjects[0], twin, *state.subjects[1:]))
    )
    assert "subject_ambiguous" in _codes(refused)


def test_duplicate_module_codes_are_settled_by_the_selection_or_refused():
    plan = _plan(classes=1)
    state = state_from(plan)
    subject = state.subjects[0]
    copy = replace(subject.modules[0], id=9999)
    doubled = replace(subject, modules=(*subject.modules, copy))
    subjects = (doubled, *state.subjects[1:])
    assert _compare(plan, replace(state, subjects=subjects)).change_counts == {}
    refused = _compare(plan, replace(state, classes=(), subjects=subjects))
    assert "module_code_ambiguous" in _codes(refused)


def _without_pair(plan):
    partners = {(m.subject, m.code): m.minutes for m in plan.modules if m.minutes}
    return replace(
        plan,
        modules=tuple(
            replace(m, minutes=partners[(m.subject, m.code)]) if not m.minutes else m
            for m in plan.modules
        ),
    )


def test_a_joint_group_the_file_no_longer_has_ends_with_an_empty_after():
    plan = _plan(classes=2, joint_pairs=1)
    result = _compare(_without_pair(plan), state_from(plan))
    [change] = [c for c in result.changes if c.kind == "joint_changed"]
    assert change.after is None and change.before


def test_a_group_with_a_class_outside_the_file_that_would_diverge_is_refused():
    plan = _plan(classes=2, joint_pairs=1)
    state = state_from(plan)
    outside = StateClass(99, "Fora do ficheiro", None, 10, 20, ())
    [group] = state.joint_groups
    wider = replace(group, class_ids=group.class_ids | {99})
    result = _compare(
        _without_pair(plan),
        replace(state, classes=(*state.classes, outside), joint_groups=(wider,)),
    )
    assert "joint_group_outside_file" in _codes(result)
    kept = _compare(plan, replace(state, classes=(*state.classes, outside), joint_groups=(wider,)))
    assert _codes(kept) == [] and kept.change_counts == {}


def test_pairs_in_both_directions_are_one_group_per_subject():
    plan = _plan(classes=2, joint_pairs=1)
    state = state_from(plan)
    first, second = plan.modules[0], plan.modules[1]  # G00 holds the hours of both
    mirrored = []
    for module in plan.modules:
        if (
            module.class_code == "10ABC-G00"
            and module.code == second.code
            and module.subject == second.subject
        ):
            module = replace(module, minutes=0)
        elif (
            module.class_code == "10ABC-G01"
            and module.code == second.code
            and module.subject == second.subject
        ):
            module = replace(module, minutes=second.minutes)
        mirrored.append(module)
    result = _compare(replace(plan, modules=tuple(mirrored)), state)
    assert result.change_counts == {}
    assert first.minutes > 0


def test_joint_modules_in_a_different_order_are_refused_on_the_first_different_row():
    plan = _plan(classes=2, joint_pairs=1)
    rows = list(plan.modules)
    zero = [i for i, m in enumerate(rows) if m.class_code == "10ABC-G01" and not m.minutes]
    rows[zero[0]], rows[zero[1]] = rows[zero[1]], rows[zero[0]]
    result = _compare(replace(plan, modules=tuple(rows)), state_from(plan))
    [issue] = [i for i in result.issues if i.code == "joint_module_order"]
    assert issue.line == rows[zero[0]].row and not result.can_commit


def test_a_new_joint_module_missing_from_the_catalogue_changes_the_group():
    plan = _plan(classes=2, joint_pairs=1)
    holder = next(m for m in plan.modules if m.class_code == "10ABC-G00" and m.minutes)
    copy = next(m for m in plan.modules if m.class_code == "10ABC-G01" and not m.minutes)
    extra = (
        replace(holder, code="909", name="Novo", row=900),
        replace(copy, code="909", name="Novo", row=901),
    )
    ordered = [
        m for m in plan.modules if m.class_code == "10ABC-G00" and m.subject == holder.subject
    ]
    result = _compare(replace(plan, modules=(*plan.modules, *extra)), state_from(plan))
    assert result.change_counts.get("joint_changed") == 1
    assert ordered


def test_modules_without_a_code_do_not_block_and_a_removed_one_is_still_named():
    plan = _plan(classes=1)
    state = state_from(plan)
    subject = state.subjects[0]
    bare = (
        StateModule(8001, None, "Sem código A", 600, 7),
        StateModule(8002, None, "Sem código B", 600, 8),
    )
    state = replace(
        state, subjects=(replace(subject, modules=(*subject.modules, *bare)), *state.subjects[1:])
    )
    link = state.classes[0].subjects[0]
    selected = replace(link, modules=(*link.modules, StateClassModule(8001, None, 600, 7)))
    state = replace(
        state,
        classes=(
            replace(state.classes[0], subjects=(selected, *state.classes[0].subjects[1:])),
            *state.classes[1:],
        ),
    )
    result = _compare(plan, state)
    assert "module_code_ambiguous" not in _codes(result)
    [removed] = [c for c in result.changes if c.kind == "module_removed"]
    assert removed.module_name == "Sem código A"


def test_a_duplicate_code_the_file_never_uses_for_that_subject_does_not_block():
    plan = _plan(classes=1)
    state = state_from(plan)
    subject = state.subjects[0]
    twins = (
        StateModule(8101, "ZZ", "Repetido 1", 600, 7),
        StateModule(8102, "ZZ", "Repetido 2", 600, 8),
    )
    subjects = (replace(subject, modules=(*subject.modules, *twins)), *state.subjects[1:])
    result = _compare(plan, replace(state, subjects=subjects))
    assert "module_code_ambiguous" not in _codes(result) and result.change_counts == {}


def test_two_file_rows_with_one_name_and_one_unnumbered_school_teacher_are_ambiguous():
    plan = _plan(teachers=3)
    twin = replace(plan.teachers[0], process_number="99999", row=plan.teachers[-1].row + 1)
    doubled = replace(plan, teachers=(*plan.teachers, twin))
    state = state_from(plan)
    nameless = replace(state.teachers[0], process_number=None)
    result = _compare(doubled, replace(state, teachers=(nameless, *state.teachers[1:])))
    assert "teacher_name_ambiguous" in _codes(result) and not result.can_commit


def _joint_case(school_groups, file_groups):
    """Classes 1..4 with one subject; school groups and file groups given as id/code sets."""
    subject = StateSubject(1, "Matemática", None, (StateModule(10, "M1", "M1", 600, 0),))
    chosen = {_key("Matemática"): subject}
    codes = {1: "A", 2: "B", 3: "C", 4: "D"}
    classes = tuple(
        ResolvedClass(code, "ABC", 10, class_id, 20, ()) for class_id, code in codes.items()
    )
    state = SchoolState(
        2026,
        (),
        (subject,),
        (),
        tuple(
            StateJointGroup(1, frozenset(ids), frozenset({10}), id=index)
            for index, ids in enumerate(school_groups, start=1)
        ),
        {},
        {},
    )
    groups = tuple(
        FileGroup(_key("Matemática"), "Matemática", frozenset(g), frozenset({"m1"}))
        for g in file_groups
    )
    return PlanComparison(classes, joint_groups=groups), state, chosen


def test_a_school_group_is_reused_by_one_write_only_and_never_dropped_when_reused():
    comparison, state, chosen = _joint_case([{1, 2}, {3, 4}], [{"A", "C"}, {"B", "D"}])
    writes, ended = joint_writes(comparison, state, chosen)
    assert sorted(w.reuse_id for w in writes) == [1, 2]
    assert not {i for w in writes for i in w.drop_ids}
    assert ended == []


def test_a_merge_reuses_one_school_group_and_drops_the_others():
    comparison, state, chosen = _joint_case([{1, 2}, {3, 4}], [{"A", "B", "C", "D"}])
    [write], ended = joint_writes(comparison, state, chosen)
    assert (write.reuse_id, write.drop_ids) == (1, (2,)) and ended == []


def test_a_split_reuses_the_group_once_and_creates_the_other():
    comparison, state, chosen = _joint_case([{1, 2, 3, 4}], [{"A", "B"}, {"C", "D"}])
    writes, ended = joint_writes(comparison, state, chosen)
    assert sorted(w.reuse_id or 0 for w in writes) == [0, 1]
    assert not {i for w in writes for i in w.drop_ids} and ended == []


def test_a_joint_group_whose_classes_all_drop_the_subject_ends_and_is_listed():
    plan = _plan(classes=2, joint_pairs=1)
    state = state_from(plan)
    subject = next(m.subject for m in plan.modules if not m.minutes)
    dropped = replace(plan, modules=tuple(m for m in plan.modules if m.subject != subject))
    result = _compare(dropped, state)
    [change] = [c for c in result.changes if c.kind == "joint_changed"]
    assert change.subject == subject and change.after is None and change.before
    assert result.can_commit
    [group] = state.joint_groups
    ended = joint_writes(result, state, {_key(s.name): s for s in state.subjects})[1]
    assert ended == [group.id]


def _joint_classes(values):
    """Three classes with one subject and one joint module; values: code -> (minutes, teacher)."""
    return {
        code: ResolvedClass(
            code,
            "ABC",
            10,
            None,
            20,
            (
                ResolvedSubject(
                    "Matemática",
                    None,
                    (ResolvedModule(index + 2, "M1", "M1", minutes, 0, teacher, None),),
                ),
            ),
        )
        for index, (code, (minutes, teacher)) in enumerate(values.items())
    }


def test_classes_joined_through_another_module_need_the_same_hours_and_teacher():
    group = FileGroup(
        _key("Matemática"), "Matemática", frozenset({"A", "B", "C"}), frozenset({"m1"})
    )
    same, hours, teacher = [], [], []
    ok = _joint_classes({"A": (600, "1"), "B": (600, "1"), "C": (600, "1")})
    assert _joint_group_is_valid(group, ok, same) and not same
    other_hours = _joint_classes({"A": (600, "1"), "B": (600, "1"), "C": (900, "1")})
    assert not _joint_group_is_valid(group, other_hours, hours)
    other_teacher = _joint_classes({"A": (600, "1"), "B": (600, "1"), "C": (600, "2")})
    assert not _joint_group_is_valid(group, other_teacher, teacher)
    assert [i.code for i in hours + teacher] == ["joint_module_differs"] * 2
    assert hours[0].line == 4 and teacher[0].line == 4


def test_a_module_or_subject_that_comes_back_below_what_was_given_is_refused():
    plan = _plan()
    state = state_from(plan)
    first = state.classes[0]
    link = first.subjects[0]
    module = link.modules[0]
    given = {(first.id, module.module_id): module.minutes + 60}
    without_module = replace(link, modules=link.modules[1:])
    without_link = replace(first, subjects=first.subjects[1:])
    for classes in (
        (replace(first, subjects=(without_module, *first.subjects[1:])), *state.classes[1:]),
        (without_link, *state.classes[1:]),
    ):
        held = replace(state, classes=classes, given_minutes=given)
        assert (first.id, link.subject_id, module.module_id) in floor_candidates(
            plan, held, NO_ANSWERS
        )
        result = _compare(plan, held)
        assert "module_hours_below_given" in _codes(result)
        assert not result.can_commit


def _with_outside_member():
    """A school group {G00, G01, outside}: the outside class holds the same joint modules."""
    plan = _plan(classes=2, joint_pairs=1)
    state = state_from(plan)
    [group] = state.joint_groups
    source = next(
        c for c in state.classes if group.subject_id in {s.subject_id for s in c.subjects}
    )
    link = next(s for s in source.subjects if s.subject_id == group.subject_id)
    outside = StateClass(99, "Fora do ficheiro", None, 10, 20, (link,))
    wider = replace(group, class_ids=group.class_ids | {99})
    return plan, replace(state, classes=(*state.classes, outside), joint_groups=(wider,)), group


def _edit_joint_rows(plan, group_subject, edit):
    joint = {m.subject for m in plan.modules if not m.minutes}
    rows = [edit(m) if m.subject in joint and m.code == group_subject else m for m in plan.modules]
    return replace(plan, modules=tuple(rows))


def test_a_kept_group_with_a_class_outside_the_file_is_refused_when_values_would_diverge():
    plan, state, _ = _with_outside_member()
    assert _compare(plan, state).change_counts == {}
    code = next(m.code for m in plan.modules if not m.minutes)
    teacher = next(t.process_number for t in plan.teachers if t.process_number)
    hours = _edit_joint_rows(
        plan, code, lambda m: replace(m, minutes=m.minutes + 60 if m.minutes else 0)
    )
    other = next(
        t.process_number
        for t in plan.teachers
        if t.process_number != next(m.teacher_process for m in plan.modules if m.code == code)
    )
    moved = _edit_joint_rows(plan, code, lambda m: replace(m, teacher_process=other))
    assert teacher
    rows = list(plan.modules)
    joint_rows = [
        i
        for i, m in enumerate(rows)
        if m.subject == plan.modules[next(i for i, m in enumerate(rows) if not m.minutes)].subject
    ]
    by_class: dict[str, list[int]] = {}
    for i in joint_rows:
        by_class.setdefault(rows[i].class_code, []).append(i)
    for indexes in by_class.values():
        rows[indexes[0]], rows[indexes[1]] = rows[indexes[1]], rows[indexes[0]]
    reordered = replace(plan, modules=tuple(rows))
    for changed in (hours, moved, reordered):
        assert "joint_group_outside_file" in _codes(_compare(changed, state)), changed
