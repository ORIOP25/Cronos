# Occurrences and Substitutions

## Purpose

This document describes absences (*Faltas*), occurrence decisions, and substitutions (*Substituições*).

## Intended Reader

This document targets backend engineers, frontend engineers, and school administrators.

## Prerequisites

Read [Lesson Execution](LESSON_EXECUTION.md) and [Scheduler Engine](../03_scheduler_engine/README.md).

## What the System Does

Cronos records an occurrence on a published v1 lesson log when a lesson needs an operational decision.
An administrator records the decision `GIVEN`, `GAP`, or `SUBSTITUTED`.
A substitution creates a planned substitute lesson. Execution starts only when the substitute lesson is concluded.

## Why the Behavior Exists

A pending occurrence signals a problem. It must not change progress or debt.
Debt exists only after the direction decides `GAP` or `SUBSTITUTED`.
Planning a substitution must not anticipate curricular execution.

## Components and Ownership

| Responsibility | Implementation |
| :--- | :--- |
| API | `backend/app/api/v1/endpoints/occurrences.py` |
| Scheduler v1 consumer | `backend/app/scheduler/infrastructure/occurrences.py` |
| Absence of several days | `backend/app/scheduler/infrastructure/absence_period.py`, `frontend/src/features/operations/AbsencePeriod.jsx` |
| Substitute execution | `backend/app/scheduler/infrastructure/operations.py` |
| Models | `SchedulerLessonLogV1`, `OperationalScheduleBlock`, and the v1 curricular ledger |
| UI | `frontend/src/pages/Occurrences.jsx` |

Routes under `/api/v1/occurrences`: `GET /` (list), `GET /debts`, `GET /{id}`, `PATCH /{id}` (decision), and `POST /{id}/cancel`.
Substitute routes are `GET /{id}/substitutes/recommendations` and `GET /{id}/substitutes/diagnostics`.
Create a v1 occurrence through the scheduled lesson workflow, or for a whole absence through [the absence of several days](#absence-of-several-days). There is no standalone create or general substitute listing route.

## Data or Request Flow

1. A teacher or administrator registers an occurrence. The system creates no debt and no execution.
2. The administrator decides `GIVEN`, `GAP`, or `SUBSTITUTED`.
3. `GIVEN` requires the lesson end instant, then credits the original subject.
4. `GAP` creates the original-subject debt claim once.
5. `SUBSTITUTED` creates the same debt claim and an active operational block for the substitute.
6. The substitute or an administrator concludes the operational block.
7. The conclusion credits only the substitute subject. The original debt remains.
8. A reversal compensates only the effects of the occurrence.

## Absence of Several Days

The direction chooses the teacher, the first day and the last day, sees every lesson with a suggested substitute, and confirms once.
The button **Registar falta** opens the screen from Faltas (`/absences?register=1`) and from the timetable of a teacher.

- `POST /absence-period/preview` runs the real registration inside a savepoint and always undoes it. Each suggestion counts with the earlier ones.
- `POST /absence-period` repeats the calculation. It saves everything, or nothing: when the `fingerprint` of the preview no longer matches, it returns `409 absence_period_changed`.
- Each new lesson ends as substituted, `GAP`, or pending. A pending lesson blocks the generation until somebody decides it.
- A lesson with an absence or already given stays as it is. A group lesson appears without a decision.
- An optional start time applies only to the first day, and an end time only to the last day.
- A period has at most 31 days. Above 5 days with lessons, the screen suggests a rule with dates, which rebuilds the timetable instead of asking for a substitute in each lesson.
- The calculation reads the configuration of the school once (`backend/app/scheduler/infrastructure/steady_reads.py`), because the school-year lock is held and an absence changes only logs, substitutions, and debt. A read that an absence can change must not carry the `@steady` mark.

Limits: a teacher who is absent on the same days, but free at that hour, can still be suggested. Lessons where the absent teacher is the substitute of somebody else are not in the list.

## Contracts and Invariants

- The API state is `OPEN_PENDING`, `DECIDED_GIVEN`, `DECIDED_GAP`, `DECIDED_SUBSTITUTED`, or `REVOKED`.
- The v1 lesson log stores the decision, instant, author, and reversal reason.
- A pending occurrence has no open debt and no execution.
- Debt totals use the active school year timezone for `as_of_date` and overdue classification.
- An open claim is overdue when its origin date is on or before that school date.
- A decision repeated with the previous version returns the current state without new writes.
- A stale version returns `409 OCCURRENCE_STALE_VERSION` without partial effects.
- `GIVEN` before the lesson end returns `422 lesson_not_finished`.
- A planned substitution reports `hours_given` as zero.
- A planned substitution already uses the hours of the substitute subject: a candidate needs room for the lesson after every substitution still to give (`no_capacity`), and the module of a new one comes after the earlier ones. A generation takes those hours in module order (`_apply_operational_demand`).
- A candidate also needs hours beyond the published lessons that the next generation cannot take away: those of the protected days and those already given without a log (`hours_already_booked`).
- A substitute lesson beyond the last hour of its subject is completed and credits what is left, possibly nothing.
- The open debt that no lesson can recover, but that a planned substitution of the subject will pay, does not refuse a generation (`debt_after_substitutions`).
- Completing the substitute block credits only the substitute curricular assignment.
- Reversing a completed substitute block requires explicit confirmation.
- A reported absence without a decision blocks schedule generation (`409 pending_reviews`).
- The normal summary route cannot change the state of a lesson with an active decision: `OCCURRENCE` with `GAP` or `SUBSTITUTED`, or `COMPLETED` with `GIVEN`. Text edits keep the decision.
- `GIVEN → GAP` and `GIVEN → SUBSTITUTED` compensate the original execution in the same transaction.
- A gap compensated by `GIVEN` creates a new debt claim on the next `GAP` cycle.
- A later lesson log starts a new cycle on a revoked occurrence: `OCCURRENCE`, `SUBMITTED` or `COMPLETED`. The new cycle clears the old `decision`, `decided_at` and `decided_by_membership_id`, and keeps the revocation audit (`revoked_at`, `revoked_by_membership_id`, `revoked_reason`) on the row.
- A stale decision left on `SUBMITTED`, `REJECTED`, `REVOKED` or another `COMPLETED` row does not block approval, resubmission or a new log; the next write clears it. No data migration is needed.
- The weekly projection reports a revoked lesson log as `PENDING`, with its occurrence state preserved as `REVOKED`.
- Premature historical `COMPLETED` logs appear as `GIVEN` when `logged_at` precedes the lesson end.
- This projection does not invent a historical decision or change the ledger.
- A reversal follows source lessons across published versions and compensates the original execution origin.
- A reversal cancels debt after reversing execution, including reopened settlements from historical provisional claims.
- Debt claims follow source lessons across published versions. Each claim contributes only its remaining balance to debt totals.
- Deselecting a module annuls the open debt on its lessons as a negative debt revision. The claim stays, and re-selecting the module does not restore the debt.
- When a module of a class moves to another teacher, the open debt on its lessons moves with it: the old claim gets a negative revision (`module-moved:{claim_id}`) and the new owner gets a claim with the same origin and origin date and the next revision of that origin. A debt decided after the move (`GAP` or `SUBSTITUTED`) goes to the current owner. A lesson with modules of several owners splits the debt by slice minutes.
- A substitute is an assignment of the substitute subject for that teacher: a subject shared by several teachers checks the assignment of the candidate, not the first one. Another teacher of the same subject may substitute when they own another module of the class still to give; the substitute lesson credits its own module and the missed module stays in debt with its owner. A joint substitute needs own modules in every member class.
- A candidate whose substitute subject would break the class block limits (maximum consecutive or daily blocks, with `BLOCK_EXCEPTION` rules) is excluded with `block_limit`.
- A candidate who has a lunch break that day, and would lose it with this lesson, is excluded with `teacher_lunch`. A day without a lunch break before the lesson does not exclude anybody. When the day has two buildings, `travel` covers the trip and the lunch together.
- Substitute recommendations come ordered by `rank`: more missing hours of the class in the substitute subject (unplaced minutes of the active version plus open debt, summed over every assignment of the class and subject), then already teaching on the date, then not in Adicionais, then the folded teacher and subject names and the teacher id. Each recommendation carries a written Portuguese `justification` with the missing hours, whether the teacher already teaches on that date and whether the period marks Adicionais.
- Repeating cancellation can reconcile residual historical debt in an open week. It preserves revocation metadata and adds only needed debt revisions.
- Valid completed lessons without an occurrence decision stay outside occurrence history.
- An internship flow withdraws its lessons and records a `GAP` decision for each. Withdrawn-lesson absences stay listed after a new schedule version.
- A withdrawn lesson accepts only a `GAP` decision; any other decision returns `409`.
- The diagnostics endpoint explains each excluded candidate with a structured reason and a setup path, and lists eligible candidates in the same recommendation order.
- The list groups the sibling logs of a joint lesson into one card. Each item carries `joint_lesson.classes` with `class_id`, `class_name`, `operational_state`, `status`, `version`, and `id` per member class.
- `PATCH /api/v1/occurrences/{id}` accepts `class_ids`. The decision applies to those member classes in one transaction after locking every sibling log by `id`. By default it applies only to the indicated line.
- `GIVEN` and `GAP` can be decided per class. `SUBSTITUTED` applies to every member class and requires every sibling to be a pending occurrence; a completed or already decided sibling returns `409`.
- The payload `version` references the clicked line. Each sibling is decided at its own locked revision, so a joint decision never leaves a partial set.
- A joint substitute must give a subject whose joint group has exactly the same member classes, whose next residual unit for each class is that joint segment, with enough joint residual for the lesson credit. The new exclusions are `joint_classes_mismatch`, `joint_not_in_progress`, and `joint_in_progress` on a single-class lesson.
- Planning a joint substitution creates one operational block per member class. Concluding one block concludes the whole joint substitution. `absent_class_ids` cancels an absent class's block without credit, and every present class receives the same joint-frontier credit.
- An internship flow withdraws every sibling of a joint lesson and records a `GAP` for each: `Turma em estágio` on the blocked class and `Aula conjunta retirada por estágio de {turma}` on the others.

## States and Transitions

`OPEN_PENDING` -> `DECIDED_GIVEN`, `DECIDED_GAP`, `DECIDED_SUBSTITUTED`, or `REVOKED`.
A `DECIDED_SUBSTITUTED` occurrence has its own execution state: `PENDING_LOG` or `COMPLETED`.
A completed substitution can only be re-decided through a confirmed reversal.
`GIVEN -> GAP` and `GAP -> GIVEN` are allowed while the week is open. `SUBSTITUTED -> GIVEN` stays rejected.

## Failure Modes

- A future lesson returns `422 lesson_not_finished`.
- A stale version returns `409`.
- A completed substitute block without confirmation returns `409 SUBSTITUTE_LOG_LOCKED`.
- An invalid or unavailable substitute returns `409` with the first exclusion reason.
- No eligible substitute returns an empty recommendation list and a diagnostic with reasons.
- A summary route that tries to change a lesson with an active decision returns `409 occurrence_active`.

## Solver Integration

A planned substitution occupies the substitute teacher, the room, and the class
in its period. It consumes the substitute subject demand while it is pending.
The scheduler snapshot includes these reservations and the planned minutes in
its fingerprint. Completion moves the minutes to the execution ledger; the
snapshot must not count them twice.

## Verification Procedure

1. Open `/absences` as an administrator.
2. Create an occurrence from a block and confirm that the debt list stays empty.
3. Decide `GAP` and confirm the debt claim.
4. Decide `SUBSTITUTED` and confirm the planned block without execution.
5. Conclude the substitute lesson after its end instant.
6. Verify the substitute credit and the original debt.
7. Revert the occurrence and verify the compensation entries.
8. Use `Reconciliar dívida` on a reverted occurrence with historical residue.
9. Verify that debt closes while revocation metadata and history remain unchanged.

## Source Map

- `backend/app/api/v1/endpoints/occurrences.py`
- `backend/app/scheduler/infrastructure/occurrences.py`
- `backend/app/scheduler/infrastructure/operations.py`
- `backend/app/models.py`
- `frontend/src/pages/Occurrences.jsx`
- Tests: `backend/tests/integration/committed/test_scheduler_v1_occurrences.py`, `backend/tests/integration/committed/test_scheduler_v1_operations.py`, `backend/tests/integration/committed/test_joint_lesson_occurrences.py`, `backend/tests/integration/committed/test_joint_lesson_internship.py`, `backend/tests/integration/committed/test_internship_flow_scheduling.py`

## Related Documents

- [Lesson Execution](LESSON_EXECUTION.md)
- [Scheduler Engine](../03_scheduler_engine/README.md)
