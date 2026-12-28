"""Joint teaching units: segmentation, keys, deficit and precedence (WBS 2.2)."""

from __future__ import annotations

import pytest

from app.scheduler.domain.projection import ModuleRequirement
from app.scheduler.domain.teaching_units import (
    AssignmentPlan,
    JointGroupPlan,
    build_teaching_units,
    map_claim_units,
)

SUBJECT = 1
TEACHER = 7
REQUIRED = 1500

# Reference example from the tech spec: Portugues, M1..M4 joint.
MKT_MODULES = (
    ModuleRequirement(1, 1, REQUIRED),
    ModuleRequirement(2, 2, REQUIRED),
    ModuleRequirement(3, 3, REQUIRED),
    ModuleRequirement(4, 4, REQUIRED),
    ModuleRequirement(5, 5, REQUIRED),
)
MAS_MODULES = (
    ModuleRequirement(1, 1, REQUIRED),
    ModuleRequirement(2, 2, REQUIRED),
    ModuleRequirement(3, 3, REQUIRED),
    ModuleRequirement(4, 4, REQUIRED),
    ModuleRequirement(6, 6, REQUIRED),
)


def assignment(
    assignment_id,
    class_id,
    modules,
    *,
    executed=None,
    subject_id=SUBJECT,
    teacher_id=TEACHER,
    students=20,
):
    return AssignmentPlan(
        assignment_id,
        class_id,
        subject_id,
        teacher_id,
        students,
        tuple(modules),
        dict(executed or {}),
    )


def group(group_id, module_ids, members, *, subject_id=SUBJECT):
    return JointGroupPlan(group_id, subject_id, tuple(members), tuple(module_ids))


def reference_group():
    return (
        (assignment(1, 10, MKT_MODULES), assignment(2, 20, MAS_MODULES)),
        (group(1, (1, 2, 3, 4), (1, 2)),),
    )


def reference_plan(*, mkt_executed=None, mas_executed=None, published=frozenset()):
    _, groups = reference_group()
    return build_teaching_units(
        (
            assignment(1, 10, MKT_MODULES, executed=mkt_executed),
            assignment(2, 20, MAS_MODULES, executed=mas_executed),
        ),
        groups,
        published,
    )


def unit_by_key(plan, key):
    return next(unit for unit in plan.units if unit.key == key)


def test_ungrouped_assignment_keeps_its_assignment_identifier():
    plan = build_teaching_units((assignment(4, 10, MKT_MODULES),), (), frozenset())

    assert plan.unit_ids == {"A:4": 4}
    unit = plan.units[0]
    assert unit.unit_id == 4
    assert unit.key == "A:4"
    assert unit.class_ids == (10,)
    assert [module.module_id for module in unit.modules] == [1, 2, 3, 4, 5]
    assert plan.accounting_assignments == {4: (4,)}
    assert plan.precedences == ()


def test_reference_example_splits_shared_and_separate_segments():
    plan = build_teaching_units(*reference_group(), frozenset())

    assert {unit.key for unit in plan.units} == {"J:1:1", "S:1:5", "S:2:6"}
    joint = unit_by_key(plan, "J:1:1")
    assert joint.class_ids == (10, 20)
    assert [module.module_id for module in joint.modules] == [1, 2, 3, 4]
    assert [module.module_id for module in unit_by_key(plan, "S:1:5").modules] == [5]
    assert [module.module_id for module in unit_by_key(plan, "S:2:6").modules] == [6]
    assert plan.precedences == (
        (plan.unit_ids["J:1:1"], plan.unit_ids["S:1:5"]),
        (plan.unit_ids["J:1:1"], plan.unit_ids["S:2:6"]),
    )


def test_separate_module_between_shared_modules_creates_a_boundary():
    assignments = (
        assignment(
            1,
            10,
            (
                ModuleRequirement(1, 1, REQUIRED),
                ModuleRequirement(2, 2, REQUIRED),
                ModuleRequirement(3, 3, REQUIRED),
            ),
        ),
        assignment(2, 20, (ModuleRequirement(1, 1, REQUIRED), ModuleRequirement(3, 3, REQUIRED))),
    )

    plan = build_teaching_units(assignments, (group(1, (1, 3), (1, 2)),), frozenset())

    assert {unit.key for unit in plan.units} == {"J:1:1", "J:1:3", "S:1:2"}
    assert [m.module_id for m in unit_by_key(plan, "J:1:1").modules] == [1]
    assert [m.module_id for m in unit_by_key(plan, "J:1:3").modules] == [3]
    assert set(plan.precedences) == {
        (plan.unit_ids["J:1:1"], plan.unit_ids["S:1:2"]),
        (plan.unit_ids["S:1:2"], plan.unit_ids["J:1:3"]),
        (plan.unit_ids["J:1:1"], plan.unit_ids["J:1:3"]),
    }


def test_retired_module_outside_the_inputs_creates_no_boundary():
    assignments = (
        assignment(1, 10, (ModuleRequirement(1, 1, REQUIRED), ModuleRequirement(3, 3, REQUIRED))),
        assignment(2, 20, (ModuleRequirement(1, 1, REQUIRED), ModuleRequirement(3, 3, REQUIRED))),
    )

    plan = build_teaching_units(assignments, (group(1, (1, 3), (1, 2)),), frozenset())

    assert {unit.key for unit in plan.units} == {"J:1:1"}
    assert [m.module_id for m in unit_by_key(plan, "J:1:1").modules] == [1, 3]


def test_absent_class_creates_a_deficit_unit_with_the_exact_minutes():
    plan = reference_plan(mkt_executed={1: REQUIRED}, mas_executed={1: REQUIRED - 50})

    deficit = unit_by_key(plan, "D:2:1")
    assert deficit.class_ids == (20,)
    assert [module.module_id for module in deficit.modules] == [1]
    assert deficit.modules[0].required_minutes == REQUIRED
    assert dict(deficit.executed_minutes) == {1: REQUIRED - 50}
    assert "D:1:1" not in {unit.key for unit in plan.units}
    joint_unit = unit_by_key(plan, "J:1:1")
    assert dict(joint_unit.executed_minutes) == {1: REQUIRED, 2: 0, 3: 0, 4: 0}


def test_correction_ahead_creates_the_deficit_on_the_other_class():
    plan = reference_plan(mkt_executed={1: REQUIRED})

    deficit = unit_by_key(plan, "D:2:1")
    assert deficit.modules[0].required_minutes == REQUIRED
    assert dict(deficit.executed_minutes) == {1: 0}
    assert "D:1:1" not in {unit.key for unit in plan.units}


def test_deficit_and_joint_segments_have_no_within_stage_precedence():
    plan = reference_plan(mkt_executed={1: REQUIRED}, mas_executed={1: REQUIRED - 50})

    joint_id = plan.unit_ids["J:1:1"]
    deficit_id = plan.unit_ids["D:2:1"]
    assert (joint_id, deficit_id) not in plan.precedences
    assert (deficit_id, joint_id) not in plan.precedences
    assert (deficit_id, plan.unit_ids["S:2:6"]) in plan.precedences


def test_completed_unit_creates_no_precedence_and_the_chain_skips_it():
    assignments = (
        assignment(1, 10, MKT_MODULES, executed={2: REQUIRED}),
        assignment(
            2,
            20,
            (ModuleRequirement(1, 1, REQUIRED), ModuleRequirement(3, 3, REQUIRED)),
        ),
    )

    plan = build_teaching_units(assignments, (group(1, (1, 3), (1, 2)),), frozenset())

    completed = unit_by_key(plan, "S:1:2")
    residual = sum(
        module.required_minutes - completed.executed_minutes[module.module_id]
        for module in completed.modules
    )
    assert residual == 0
    assert all(completed.unit_id not in edge for edge in plan.precedences)
    assert set(plan.precedences) == {
        (plan.unit_ids["J:1:1"], plan.unit_ids["J:1:3"]),
        (plan.unit_ids["J:1:3"], plan.unit_ids["S:1:4"]),
    }


def test_published_zero_deficit_deficit_key_is_retained():
    executed = {module_id: REQUIRED for module_id in (1, 2, 3, 4)}
    plan = reference_plan(
        mkt_executed=executed,
        mas_executed=executed,
        published=frozenset({"D:2:1"}),
    )

    deficit = unit_by_key(plan, "D:2:1")
    assert [module.module_id for module in deficit.modules] == [1, 2, 3, 4]
    assert [module.required_minutes for module in deficit.modules] == [REQUIRED] * 4
    assert dict(deficit.executed_minutes) == executed
    assert plan.unit_ids["D:2:1"] in {unit.unit_id for unit in plan.units}


def test_retired_deficit_key_without_execution_is_not_created():
    executed = {module_id: REQUIRED for module_id in (1, 2, 3, 4)}
    plan = reference_plan(mkt_executed=executed, mas_executed=executed)

    assert "D:2:1" not in {unit.key for unit in plan.units}


def test_identifiers_are_deterministic_and_above_the_max_assignment_id():
    inputs = reference_group()

    first = build_teaching_units(*inputs, frozenset())
    second = build_teaching_units(*inputs, frozenset())

    assert first == second
    other_keys = sorted(key for key in first.unit_ids if not key.startswith("A:"))
    assert [first.unit_ids[key] for key in other_keys] == [3, 4, 5]
    assert {unit.key: unit.unit_id for unit in first.units} == dict(first.unit_ids)


def test_accounting_assignments_map_every_unit_to_its_payer_classes():
    plan = build_teaching_units(*reference_group(), frozenset())

    assert plan.accounting_assignments[plan.unit_ids["J:1:1"]] == (1, 2)
    assert plan.accounting_assignments[plan.unit_ids["S:1:5"]] == (1,)
    assert plan.accounting_assignments[plan.unit_ids["S:2:6"]] == (2,)


def test_units_are_immutable():
    plan = build_teaching_units((assignment(4, 10, MKT_MODULES),), (), frozenset())

    with pytest.raises(TypeError):
        plan.units[0].executed_minutes[1] = 10  # type: ignore[index]


OTHER_TEACHER = 99


def two_teacher_group():
    """Class 10 and 20 each have module 1 with one teacher and module 2 with another (W01)."""
    first, second = (ModuleRequirement(1, 1, REQUIRED),), (ModuleRequirement(2, 2, REQUIRED),)
    return (
        (
            assignment(1, 10, first),
            assignment(2, 10, second, teacher_id=OTHER_TEACHER),
            assignment(3, 20, first),
            assignment(4, 20, second, teacher_id=OTHER_TEACHER),
        ),
        (group(1, (1, 2), (1, 2, 3, 4)),),
    )


def test_two_teachers_of_a_group_plan_one_joint_unit_each_in_parallel():
    plan = build_teaching_units(*two_teacher_group(), frozenset())

    assert {unit.key for unit in plan.units} == {"J:1:1", "J:1:2"}
    assert [(unit.teacher_id, unit.class_ids) for unit in plan.units] == [
        (TEACHER, (10, 20)),
        (OTHER_TEACHER, (10, 20)),
    ]
    assert plan.precedences == ()
    assert plan.accounting_assignments[plan.unit_ids["J:1:1"]] == (1, 3)
    assert plan.accounting_assignments[plan.unit_ids["J:1:2"]] == (2, 4)


def test_joint_modules_compare_by_hours_and_order_not_by_sequence_number():
    first = (ModuleRequirement(1, 1, REQUIRED), ModuleRequirement(2, 2, REQUIRED))
    other_order_numbers = (ModuleRequirement(1, 5, REQUIRED), ModuleRequirement(2, 9, REQUIRED))
    assignments = (assignment(1, 10, first), assignment(2, 20, other_order_numbers))

    plan = build_teaching_units(assignments, (group(1, (1, 2), (1, 2)),), frozenset())

    assert {unit.key for unit in plan.units} == {"J:1:1"}
    assert [module.module_id for module in plan.units[0].modules] == [1, 2]


def test_joint_modules_in_a_different_order_are_rejected():
    first = (ModuleRequirement(1, 1, REQUIRED), ModuleRequirement(2, 2, REQUIRED))
    swapped = (ModuleRequirement(1, 2, REQUIRED), ModuleRequirement(2, 1, REQUIRED))
    assignments = (assignment(1, 10, first), assignment(2, 20, swapped))

    with pytest.raises(ValueError):
        build_teaching_units(assignments, (group(1, (1, 2), (1, 2)),), frozenset())


def test_joint_module_with_different_hours_in_two_classes_is_rejected():
    assignments = (
        assignment(1, 10, (ModuleRequirement(1, 1, REQUIRED),)),
        assignment(2, 20, (ModuleRequirement(1, 1, REQUIRED - 60),)),
    )

    with pytest.raises(ValueError):
        build_teaching_units(assignments, (group(1, (1,), (1, 2)),), frozenset())


def test_a_teacher_in_one_class_of_the_group_plans_plainly():
    assignments = (
        assignment(1, 10, (ModuleRequirement(1, 1, REQUIRED),)),
        assignment(2, 20, (ModuleRequirement(1, 1, REQUIRED),), teacher_id=OTHER_TEACHER),
    )

    plan = build_teaching_units(assignments, (group(1, (1,), (1, 2)),), frozenset())

    assert {unit.key for unit in plan.units} == {"A:1", "A:2"}
    assert plan.unit_ids == {"A:1": 1, "A:2": 2}


def test_lagging_class_of_one_teacher_gets_its_own_deficit_unit():
    """R33: one teacher took over the module; the classes had given 10 h and 8 h."""
    module = (ModuleRequirement(1, 1, 1500),)
    assignments = (
        assignment(1, 10, module, executed={1: 600}),
        assignment(2, 20, module, executed={1: 480}),
    )

    plan = build_teaching_units(assignments, (group(1, (1,), (1, 2)),), frozenset())

    assert unit_by_key(plan, "J:1:1").residual_minutes == 900
    deficit = unit_by_key(plan, "D:2:1")
    assert (deficit.class_ids, deficit.residual_minutes) == ((20,), 120)


def test_unknown_member_assignment_is_rejected_not_dropped():
    with pytest.raises(ValueError):
        build_teaching_units(
            (assignment(1, 10, MKT_MODULES),),
            (group(1, (1, 2), (1, 9)),),
            frozenset(),
        )


def test_joint_module_missing_from_a_member_is_rejected():
    assignments = (
        assignment(1, 10, MKT_MODULES),
        assignment(2, 20, (ModuleRequirement(1, 1, REQUIRED),)),
    )

    with pytest.raises(ValueError):
        build_teaching_units(assignments, (group(1, (1, 2), (1, 2)),), frozenset())


def test_group_subject_must_match_every_member():
    assignments = (
        assignment(1, 10, MKT_MODULES),
        assignment(2, 20, MAS_MODULES, subject_id=2),
    )

    with pytest.raises(ValueError):
        build_teaching_units(assignments, (group(1, (1, 2), (1, 2)),), frozenset())


def test_assignment_cannot_join_two_groups():
    assignments = (
        assignment(1, 10, MKT_MODULES),
        assignment(2, 20, MAS_MODULES),
        assignment(3, 30, MAS_MODULES),
    )
    groups = (group(1, (1, 2), (1, 2)), group(2, (1, 2), (1, 3)))

    with pytest.raises(ValueError):
        build_teaching_units(assignments, groups, frozenset())


def test_duplicate_assignment_identifiers_are_rejected():
    with pytest.raises(ValueError):
        build_teaching_units(
            (assignment(1, 10, MKT_MODULES), assignment(1, 20, MAS_MODULES)),
            (),
            frozenset(),
        )


def lagging_class():
    """Class 20 lags 120 minutes: its own unit has them, and the joint unit has 900."""
    module = (ModuleRequirement(1, 1, 1500),)
    plan = build_teaching_units(
        (
            assignment(1, 10, module, executed={1: 600}),
            assignment(2, 20, module, executed={1: 480}),
        ),
        (group(1, (1,), (1, 2)),),
        frozenset(),
    )
    return plan, plan.unit_ids["D:2:1"], plan.unit_ids["J:1:1"]


def test_debt_fills_the_own_unit_of_the_class_and_then_the_joint_one():
    plan, own, joint = lagging_class()
    debt = {5: 60, 6: 60, 7: 60, 8: 60}

    units, classes = map_claim_units(plan, {1: 10, 2: 20}, debt, {5: 2, 6: 2, 7: 2, 8: 1})

    assert units == {5: own, 6: own, 7: joint, 8: joint}
    assert classes == {5: 20, 6: 20, 7: 20, 8: 10}


def test_lessons_in_the_stability_window_take_no_new_debt():
    plan, own, joint = lagging_class()
    debt, owners = {5: 60, 6: 60}, {5: 2, 6: 2}

    units, _ = map_claim_units(plan, {1: 10, 2: 20}, debt, owners, protected={own: 60})

    assert units == {5: own, 6: joint}


def test_a_claim_that_a_lesson_of_the_window_recovers_keeps_that_unit():
    plan, own, joint = lagging_class()
    owners = {5: 2, 6: 2}

    in_joint, _ = map_claim_units(
        plan,
        {1: 10, 2: 20},
        {5: 60, 6: 60},
        owners,
        protected={joint: 60},
        held={(6, joint): 60},
    )
    partly_own, _ = map_claim_units(
        plan, {1: 10, 2: 20}, {5: 60, 6: 90}, owners, protected={own: 60}, held={(6, own): 60}
    )

    assert in_joint == {5: own, 6: joint}
    assert partly_own == {5: joint, 6: own}


def test_debt_without_room_anywhere_stays_in_the_own_unit():
    plan, own, _joint = lagging_class()

    units, _ = map_claim_units(plan, {1: 10, 2: 20}, {5: 2000}, {5: 2})

    assert units == {5: own}
