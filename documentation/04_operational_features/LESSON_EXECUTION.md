# Lesson Execution

## Purpose

This document describes lesson logs (*Sumários*) for published v1 lessons and operational substitute blocks.

## Intended Reader

This document targets frontend and backend engineers.

## Prerequisites

Read [Professional Education](../02_domain_model/PROFESSIONAL_EDUCATION.md) and [Routes and Permissions](../06_frontend_ux/ROUTES_AND_PERMISSIONS.md).

## What the System Does

While **Sumários no Cronos** is on, teachers and administrators record execution status, summary text, and notes.
With the switch off, nobody records "Aula dada" (`409 lesson_logs_disabled`); absences and their decisions still work.
The API stores one lesson log for the block target and updates progress evidence through services.

## Why the Behavior Exists

The planned block and execution record have different meanings.
Separating them preserves schedule history and supports occurrence decisions.

To change where or when a published lesson happens, see [Edits by Hand](EDITS_BY_HAND.md).

## Components and Ownership

| Responsibility | Implementation |
| :--- | :--- |
| API | `backend/app/api/v1/endpoints/schedule.py` |
| Service | `backend/app/scheduler/infrastructure/operations.py` |
| Models | `SchedulerLessonLogV1`, `CurricularExecution`, `CurricularExecutionCredit`, and operational-block `LessonLog` |
| UI | `frontend/src/components/LessonLogModal.jsx`, `frontend/src/components/WeekGrid.jsx` |

## Data or Request Flow

1. The teacher opens `/my-schedules`.
2. The frontend loads `/api/v1/schedule/week`.
3. The teacher selects an eligible block.
4. The frontend sends a `PUT` request to the lesson or operational-block log endpoint.
5. The service validates ownership and time rules.
6. The service stores the log and related ledger changes.

The write endpoints are `/api/v1/schedule/operational-blocks/{id}/log` and `/api/v1/schedule/lessons/{lesson_id}/log`.
Both use `PUT`. The operational-block route returns a lesson log; the lesson route returns `SchedulerV1LessonLogResponse`. The operational-block route requires a `V1` origin and uses the v1 ledger.
The lesson route accepts `absent_class_ids` (default empty) for a joint lesson and returns `classes`.

## Contracts and Invariants

- A v1 lesson log (`scheduler_lesson_log_v1`) is `SUBMITTED`, `REJECTED`, `COMPLETED`, `OCCURRENCE`, or `REVOKED`. A lesson without a log row reads as `PENDING`.
- An operational-block log (`lesson_log`) can store `PENDING`, `SUBMITTED`, `REJECTED`, `COMPLETED`, or `OCCURRENCE`.
- With **Aprovação de aulas** on, a teacher's `COMPLETED` request is stored as `SUBMITTED` and credits nothing until an administrator approves it. With approval off, it counts at once as `COMPLETED`. With **Sumários no Cronos** off, nobody records "Aula dada". See [Lesson Approval and Progress](LESSON_APPROVAL_AND_PROGRESS.md).
- Summary text has a maximum length of 2,000 characters.
- Notes have a maximum length of 1,000 characters.
- Teachers can edit only blocks assigned to their linked profile.
- Administrators can edit tenant blocks.
- An operational block cannot produce a new occurrence.
- A teacher cannot change an approved lesson (`409 lesson_approved`), except reporting a late `OCCURRENCE` on a lesson with `counted_automatically = True` (allowed under any switch combination; reverses automatic credit and clears `counted_automatically`).
- Execution is registered only when `now_utc >= ends_at_utc`.
- A lesson before its end instant returns `422 lesson_not_finished` and persists no effect.
- The weekly read exposes `ends_at`, `can_complete`, and `blocked_reason` per slot.
- A planned substitution exposes `substitute_execution_status` and `block_source="operational"`.
- The normal summary route cannot change the state of a lesson with an active occurrence decision.
- A joint lesson is a group of `scheduler_lesson_v1` siblings that share `(version_id, stable_key)`, date, teacher, room, interval, credit and slices. `lesson_id` may be any sibling.
- `absent_class_ids` is only valid on a joint lesson and must be a proper subset of its member classes. An unknown class returns `422 absent_class_unknown`; every class absent returns `422 absent_classes_all`.
- `COMPLETED` with absent classes credits every present class with the same summary and notes and leaves each absent class as a pending occurrence with the note `Turma ausente`. `OCCURRENCE` with empty `absent_class_ids` marks every sibling as an occurrence; `OCCURRENCE` with a strict subset `absent_class_ids` marks or reverses only those classes and leaves present siblings untouched.
- The service locks every sibling log by `id` and applies all writes in one transaction. A later correction reverses or credits only the class whose state changed.
- The lesson-route response adds `classes` with `class_id`, `status`, and `credited_minutes` per member class. Its top-level `credited_minutes` counts the physical lesson once; `classes[].credited_minutes` carries the per-class detail.
- Completing a lesson credits the planning view. A module deselected after publication never receives new credit: the credit follows the next selected module. A joint lesson credits the joint progress identically for every present class; a deficit (`D`) unit keeps its per-class frontier. Already logged credits are untouched.

## States and Transitions

The log states and transitions are owned by [Lesson Approval and Progress](LESSON_APPROVAL_AND_PROGRESS.md#states-and-transitions).
Without approval, a teacher's "Aula dada" goes straight to `COMPLETED`.
An occurrence log creates or reuses an active occurrence.
A completed log credits the executed block through the progress service.
Completing a `V1` operational block credits the substitute curricular assignment once.

## Failure Modes

- A future block cannot be marked completed before its timeslot ends.
- A teacher cannot update another teacher's block.
- An inactive block returns not found.
- A closed week rejects changes.
- A completed substitution block needs an explicit reversal confirmation.

## Verification Procedure

1. Sign in with a linked teacher.
2. Open `/my-schedules`.
3. Open an eligible past block.
4. Save `COMPLETED` with a summary.
5. Verify the log and progress response.

## Source Map

- `backend/app/api/v1/endpoints/schedule.py`
- `backend/app/scheduler/infrastructure/operations.py`
- `backend/app/models.py`
- `frontend/src/components/LessonLogModal.jsx`
- Tests: `frontend/src/test/MySchedules.test.jsx`, `frontend/src/test/WeekGrid.test.jsx`, `backend/tests/integration/committed/test_joint_lesson_operations.py`

## Related Documents

- [Occurrences and Substitutions](OCCURRENCES_AND_SUBSTITUTIONS.md)
- [Lesson Approval and Progress](LESSON_APPROVAL_AND_PROGRESS.md)
