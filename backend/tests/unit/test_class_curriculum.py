"""Pure rule: the modules of one class subject become requirements per teacher."""

from app.scheduler.domain.class_curriculum import (
    ClassModule,
    ClassRequirement,
    orders_for_added_modules,
    own_orders_are_valid,
    replacement_teacher,
    requirements_by_teacher,
)

A, B = 11, 12


def module(module_id, teacher=A, minutes=1500, order=None, selected=True):
    order = module_id - 1 if order is None else order
    return ClassModule(module_id, teacher, minutes, order, selected)


def rows(result, teacher):
    return {
        row.module_id: (row.sequence, row.required_minutes, row.planned) for row in result[teacher]
    }


def test_one_teacher_gets_every_selected_module_in_catalogue_order():
    result = requirements_by_teacher([module(1), module(2, minutes=3000)], {}, {})

    assert result == {
        A: (
            ClassRequirement(1, 1, 1500, True),
            ClassRequirement(2, 2, 3000, True),
        )
    }


def test_each_module_goes_to_its_own_teacher():
    result = requirements_by_teacher([module(1, teacher=A), module(2, teacher=B)], {}, {})

    assert rows(result, A) == {1: (1, 1500, True)}
    assert rows(result, B) == {2: (2, 1500, True)}


def test_the_same_module_keeps_the_hours_of_each_class():
    short = requirements_by_teacher([module(1, minutes=1500)], {}, {})
    long = requirements_by_teacher([module(1, minutes=3000)], {}, {})

    assert rows(short, A) == {1: (1, 1500, True)}
    assert rows(long, A) == {1: (1, 3000, True)}


def test_a_swapped_order_swaps_the_sequences():
    result = requirements_by_teacher([module(1, order=1), module(2, order=0)], {}, {})

    assert rows(result, A) == {1: (2, 1500, True), 2: (1, 1500, True)}


def test_the_new_owner_gets_the_hours_the_old_teacher_did_not_give():
    modules = [module(1, teacher=B)]
    result = requirements_by_teacher(modules, {A: {1: 600}}, {A: {1}})

    assert rows(result, B) == {1: (1, 900, True)}
    assert rows(result, A) == {1: (1, 1500, False)}


def test_a_module_with_no_minutes_left_for_the_owner_makes_no_requirement():
    modules = [module(1, teacher=B)]
    result = requirements_by_teacher(modules, {A: {1: 1500}}, {A: {1}})

    assert B not in result
    assert rows(result, A) == {1: (1, 1500, False)}


def test_a_credited_owner_without_minutes_left_keeps_a_closed_row():
    result = requirements_by_teacher([module(1, teacher=A)], {B: {1: 1500}, A: {1: 0}}, {A: {1}})

    assert rows(result, A) == {1: (1, 1500, False)}


def test_a_retired_module_with_credit_stays_closed():
    modules = [module(1), module(2, selected=False)]
    result = requirements_by_teacher(modules, {A: {2: 300}}, {A: {2}})

    assert rows(result, A) == {1: (1, 1500, True), 2: (2, 1500, False)}


def test_a_retired_module_without_credit_is_dropped():
    result = requirements_by_teacher([module(1), module(2, selected=False)], {}, {})

    assert rows(result, A) == {1: (1, 1500, True)}


def test_a_selected_module_without_teacher_makes_no_requirement():
    result = requirements_by_teacher([module(1, teacher=None), module(2)], {}, {})

    assert rows(result, A) == {2: (2, 1500, True)}


def test_a_retired_sequence_never_collides_with_a_class_order():
    modules = [module(1, order=1), module(2, selected=False, order=1)]
    result = requirements_by_teacher(modules, {A: {2: 300}}, {A: {2}})

    sequences = [row.sequence for row in result[A]]
    assert rows(result, A)[1] == (2, 1500, True)
    assert len(set(sequences)) == 2


def test_the_only_assignment_goes_to_the_only_new_owner():
    assert replacement_teacher([module(1, teacher=B), module(2, teacher=B)], {A}) == B


def test_no_replacement_when_the_owner_already_has_an_assignment_or_owners_differ():
    assert replacement_teacher([module(1, teacher=A)], {A}) is None
    assert replacement_teacher([module(1, teacher=B), module(2, teacher=A)], {A}) is None
    assert replacement_teacher([module(1, teacher=B)], {A, 13}) is None
    assert replacement_teacher([module(1, teacher=B, selected=False)], {A}) is None


def test_own_orders_are_all_or_none_and_unique():
    assert own_orders_are_valid([None, None])
    assert own_orders_are_valid([])
    assert own_orders_are_valid([1, 0, 5])
    assert not own_orders_are_valid([0, None])
    assert not own_orders_are_valid([2, 2])


def test_added_modules_go_after_the_own_order_of_the_class():
    assert orders_for_added_modules([1, 0], [7, 8]) == {7: 2, 8: 3}
    assert orders_for_added_modules([4], [7]) == {7: 5}


def test_added_modules_get_no_order_when_the_class_has_no_complete_own_order():
    assert orders_for_added_modules([], [7]) == {}
    assert orders_for_added_modules([None, None], [7]) == {}
    assert orders_for_added_modules([1, None], [7]) == {}
    assert orders_for_added_modules([1, 0], []) == {}
