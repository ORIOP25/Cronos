from dataclasses import replace

from app.services.school_plan_diff_policy import (
    PlanAnswers,
    SchoolState,
    StateClass,
    StateClassModule,
    StateClassSubject,
    StateJointGroup,
    StateModule,
    StateSubject,
    StateTeacher,
    compare_school_plan,
)
from app.services.school_plan_policy import parse_school_plan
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


def test_hours_below_the_hours_already_given_are_refused_with_both_values():
    plan = _plan()
    state = state_from(plan)
    module = state.classes[0].subjects[0].modules[0]
    state = replace(state, given_minutes={(state.classes[0].id, module.module_id): 400})
    result = _compare(plan, state)
    assert "module_hours_below_given" in _codes(result)
    assert not result.can_commit
    [issue] = [i for i in result.issues if i.code == "module_hours_below_given"]
    assert "6" in issue.message and "400" not in issue.message and issue.field == "G2"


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
