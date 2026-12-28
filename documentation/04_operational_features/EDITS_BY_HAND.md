# Edits by Hand

## Purpose

This document describes how the direction moves, creates, removes and undoes one published lesson.

## Intended Reader

This document targets frontend and backend engineers.

## Prerequisites

Read [Scheduler Engine](../03_scheduler_engine/README.md) and [Occurrences and Substitutions](OCCURRENCES_AND_SUBSTITUTIONS.md).

## What the System Does

An administrator corrects the active timetable from the **Horários** page, one lesson at a time, without a new generation.
A joint lesson changes for all its classes.

## Why the Behavior Exists

A new generation takes minutes and can move other lessons. A single correction must touch only one lesson and answer in seconds.

## Components and Ownership

| Responsibility | Implementation |
| :--- | :--- |
| API | `backend/app/api/v1/endpoints/lesson_edits.py` |
| Judge | `backend/app/scheduler/domain/manual_edit.py` (`HandEditor`), over the checks of `validate_candidate` |
| Reads, writes and history | `backend/app/scheduler/infrastructure/manual_edit.py` |
| UI | `frontend/src/components/schedules/LessonPlaces.jsx`, `CreateLessonModal.jsx`, `RemoveLessonConfirm.jsx`, `LessonHistory.jsx` |

The routes are in the [API Reference](../05_backend_api/API_REFERENCE.md).

## Data or Request Flow

1. The screen asks for the places of one week. Each hour comes with its room and notices, or with the reasons that refuse it.
2. The direction chooses an hour. The request carries the hour and the room that the screen showed.
3. The server takes the lock of the school year, judges the edit again, writes it, and stores one history event.
4. The planning revision goes up, so a pending proposal becomes stale.

## Contracts and Invariants

- The list of places and the writing call the same function. The validator of the generation accepts what a move or a creation accepts. A removal and its undo are the exception: they can leave a partial lesson that the validator refuses, until the next generation.
- An edit never changes past lessons, absences, debts or credits.
- A move keeps the hours of each class and module. A removal turns them into hours to place, and a creation uses hours to place.
- A lesson that started, has a record or an absence, or sits at a fixed hour of a school rule is locked. So is a lesson whose teacher or modules changed after the publication: generate first.
- Undo reverses only the last edit of a lesson of the active timetable, and stores a new event.

## States and Transitions

Published lesson -> moved or removed. Hours to place -> created. Undo returns to the previous state.
The history holds the state. No column does.

## Failure Modes

- Another person changed the lesson: `409 lesson_changed`. The screen reads the timetable again.
- The edit breaks a rule: `409 lesson_edit_refused`, with the reasons.
- The lesson is locked: `409 lesson_edit_locked`.
- A later edit exists: `409 lesson_edit_not_last`.

## Verification Procedure

1. Open **Horários**, choose a class, and open a future lesson.
2. Select **Mover aula**, choose a green hour, and confirm.
3. Open **Mudanças feitas à mão** and select **Desfazer**.
4. Run `test_lesson_move_api.py` with the integration command of the [Command Reference](../00_getting_started/COMMAND_REFERENCE.md#verification-by-change-type).

## Source Map

- `backend/app/scheduler/domain/manual_edit.py`, `backend/app/scheduler/infrastructure/manual_edit.py`
- `frontend/src/components/schedules/`, `frontend/src/features/scheduling/data.js`
- Tests: `backend/tests/unit/test_manual_edit_v1.py`, `backend/tests/integration/committed/test_lesson_places_api.py`, `test_lesson_move_api.py`, `test_lesson_create_remove_api.py`, `frontend/e2e/scheduler/manual-edit.spec.js`

## Related Documents

- [Occurrences and Substitutions](OCCURRENCES_AND_SUBSTITUTIONS.md)
- [Lesson Execution](LESSON_EXECUTION.md)
- [Scheduler Engine](../03_scheduler_engine/README.md)
