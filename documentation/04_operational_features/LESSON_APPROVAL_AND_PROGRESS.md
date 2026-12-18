# Lesson Approval and Progress

## Purpose

This document describes per-lesson approval, progress ledger accounting, debt, and recovery delivery.

## Intended Reader

This document targets backend engineers, frontend engineers, and reporting owners.

## Prerequisites

Read [Lesson Execution](LESSON_EXECUTION.md) and [Occurrences and Substitutions](OCCURRENCES_AND_SUBSTITUTIONS.md).

## What the System Does

A teacher records each lesson when it ends. "Aula dada" sends the lesson to the administrator; it does not count yet.
The administrator approves or rejects each lesson, or every pending lesson of one teacher at once.
An approved lesson counts for progress, debt, and the scheduler history. A rejected lesson returns to the teacher with the reason.
There is no weekly submission or weekly closure.
A school can change this flow with two switches in `/config`, described in [School Configuration](../02_domain_model/SCHOOL_CONFIGURATION.md#sumários-e-aprovação-de-aulas): without approval, "Aula dada" counts at once; without lesson logs, nobody records "Aula dada".

Progress views aggregate append-only completed and debt minute deltas.
The teacher progress view uses the same v1 execution and open-debt projection as the class dashboard when curricular assignments exist.
Schools without v1 assignments retain the legacy ledger projection.
Progress displays hours rounded to one decimal; debt endpoints retain exact minute totals expressed as hours.

## Why the Behavior Exists

The school closes each lesson as soon as it ends, without waiting for the end of the week.
The scheduler treats every completed lesson as the past. A lesson that nobody reviewed must not count as the past, so generation waits until every lesson and reported absence has a decision.
The [tech spec](LESSON_APPROVAL_TECH_SPEC.md) records the product decisions.

## Components and Ownership

| Responsibility | Implementation |
| :--- | :--- |
| Teacher submission | `record_lesson_log` and `record_operational_lesson_log` with `requires_approval` in `backend/app/scheduler/infrastructure/operations.py` |
| Approval API | `backend/app/api/v1/endpoints/lesson_approvals.py` |
| Approval service | `backend/app/services/lesson_approval_service.py` |
| Generation gate | `backend/app/scheduler/domain/eligibility.py` (`PENDING_REVIEWS`), `backend/app/scheduler/infrastructure/jobs.py` |
| Automatic count of past lessons | `settle_past_lessons` in `backend/app/scheduler/infrastructure/planned_credit.py`; pure rule in `backend/app/scheduler/domain/planned_credit.py` |
| Progress services | `backend/app/services/teacher_service.py`, `class_service.py`, `backend/app/scheduler/infrastructure/progress.py` |
| Ledger models | v1 (authoritative when curricular assignments exist): `backend/app/scheduler/infrastructure/models.py` (`CurricularExecution`, `CurricularDebt` and revisions). Legacy fallback: `backend/app/models.py` (`ProgressLedgerEntry`) |
| UI | `frontend/src/pages/LessonApprovals.jsx` (`/lesson-approvals`), `MySchedules.jsx`, `MyProgress.jsx`, `frontend/src/components/LessonLogModal.jsx` |

Routes under `/api/v1/lesson-approvals` (administrator only): `GET /` lists pending lessons and `POST /decisions` approves or rejects one or more lessons.

## Data or Request Flow

1. The teacher opens `/my-schedules` and clicks "Aula dada" on a finished lesson.
2. The lesson log becomes `SUBMITTED`. No execution is written.
3. The administrator opens `/lesson-approvals` and selects a teacher.
4. The administrator approves or rejects one lesson, or all lessons of that teacher.
5. Approval writes the lesson as `COMPLETED` with the teacher as author and credits the curriculum.
6. Rejection stores the reason. The teacher sees it, corrects the lesson, and sends it again.
7. Progress and debt views read the ledger and occurrence data.

When the administrator records "Aula dada" directly, the lesson is approved in the same step.
The dashboard alert "aulas por aprovar" opens `/lesson-approvals`.

## Contracts and Invariants

- Only `COMPLETED` counts as a given lesson in progress, debt, and scheduler history. `SUBMITTED` and `REJECTED` never carry execution or debt.
- Only an administrator moves a log to `COMPLETED` or `REJECTED`.
- A teacher cannot change an approved lesson: `409 lesson_approved`.
- A rejection needs a non-blank reason of at most 500 characters: `422 rejection_reason_required`.
- One decision request applies every item or none. An item that is not pending returns `409 lesson_not_pending`.
- A joint lesson is approved or rejected as one logical lesson. Absent member classes stay as occurrences from the moment the teacher sends the lesson.
- A joint substitution sends only the present blocks. Approval cancels the absent blocks, as a direct completion does.
- Generation and grid changes return `409 pending_reviews` while a lesson is `SUBMITTED` or a reported absence has no decision. `GET /api/v1/scheduler/status` shows the blocker `PENDING_REVIEWS`.
- Missing lesson logs on the dashboard count lessons without a log, revoked logs, and rejected logs.
- Ledger entries require non-zero deltas and unique idempotency keys.
- A lesson approved after its module moved to another teacher still credits its own module on the teacher of the lesson, while the class has hours left in that module. The new owner then plans that many minutes less. When the module has no hours left, the credit goes to the planning frontier of the teacher of the lesson.
- Both switches default to on. A school without a settings row behaves as both on (`operations.lesson_switches`).
- Approval off, lesson logs on: a teacher's "Aula dada" is `COMPLETED` at once, for normal, joint and substitute lessons. A teacher still cannot change a lesson that is already `COMPLETED`: `409 lesson_counted` ("Esta aula já conta. Peça ao administrador para a corrigir."), because nobody approved it.
- Lesson logs off: nobody records "Aula dada", teacher or administrator, for normal, joint and substitute lessons: `409 lesson_logs_disabled`. The guard sits on the two `PUT` log endpoints (`enforce_switches=True`). Absences, occurrence decisions, substitutions and approvals call the record functions without it and keep working.
- Turning approval off, or lesson logs off, while lessons wait for approval returns `409 lesson_approvals_pending` and saves nothing. `error.context.pending` lists each waiting lesson (`kind`, `date`, `start_time`, `end_time`, `class_names`, `subject_name`, `teacher_name`), including submitted substitute lessons. The check runs under the school-year state lock, so a lesson submitted at the same moment cannot slip through.
- Lesson logs off: only an absence without a decision still blocks generation (`PENDING_REVIEWS`), because no lesson can wait for approval. A grid change no longer asks for a log on past lessons.
- Lesson logs off: `settle_past_lessons(db, organization_id, year, now_utc)` counts the past lessons of the active timetable in one batch, under the school-year lock. No caller runs it yet. A lesson counts when its end has passed and it has no log or a `REJECTED` one. A lesson with an absence waiting for a decision, or any other log status, does not count, and one already `COMPLETED` is never counted again. A `REVOKED` log (a cancelled absence) counts again once the lesson has ended, also when it was never counted; the recount clears the decision and keeps the revocation audit. It writes what a teacher's log writes (origin `lesson-log:{lesson_id}`, the stored slices, author the lesson's teacher, `COMPLETED`) and sets `counted_automatically`. It moves neither `input_revision` nor `planning_revision`, and does nothing while a generation is queued or running. It reads per assignment, never per lesson. A lesson the modules can no longer take is `COMPLETED` without hours and returns a warning; a partial fit credits what is left, first in the module its slice names (also one the teacher no longer owns, up to the class's room) and then in sequence. A lesson whose copy in an earlier version is already credited (same assignment and instants) is only closed with a `COMPLETED` log. Each assignment settles in its own savepoint: if its credits cannot be written, its lessons stay uncounted with a warning and the other assignments still count. A rejected log keeps the teacher's text. `record_executions` in `progress.py` credits several lessons of one assignment with one read of its history.
- Lesson logs off, late absence: a teacher may report `OCCURRENCE` over a lesson the timetable counted (`counted_automatically`); the hours leave through a reversal entry (the ledger keeps both), `counted_automatically` becomes false and no debt exists until the direction decides. A lesson a person completed or decided as "dada" stays locked: `409 lesson_counted`. Decision "furo" opens the debt as before, capped to the hours the module still has (nothing when the lesson counted none); "dada" counts the lesson as a person's decision and credits what still fits (`credit_what_fits` in `record_lesson_log`, used only while logs are off) (`counted_automatically` false); cancelling the absence counts the lesson again at the next run once its end has passed. Every write or decision by a person sets `counted_automatically` to false.
- Lesson logs off, planned substitution: `settle_past_lessons` also counts every substitute block still waiting for its log (`PENDING_LOG`) whose lesson has ended (`settle_past_substitutions` in `planned_credit.py`). The substitute subject earns the credit once under origin `substitution:{occurrence_id}:{teacher_id}`, paying its oldest open debt and releasing the recovery reservation. The block becomes `COMPLETED` with a `LessonLog` flagged `counted_automatically`. A joint substitution credits every present class with the same minutes. The settlement credits what fits (`_substitution_credits`): a substitute subject with fewer hours left than the lesson lasts earns the rest of its hours, and the module the lesson was planned for still counts after it moved to another teacher (W07, `load_late_room`). A subject with no hours, or no modules at all, completes the block without credit and returns a distinct warning. The ledger origin is unique per school, so the revision follows the origin over every assignment of the school. Each lesson settles in a savepoint, so a failure (including a ledger clash) becomes a warning and the rest continue. A hand-made substitution still refuses a lesson that does not fit, through `single_substitution_credits` and `joint_substitution_credits` in `operations.py`, and saving a joint substitution that the settlement already counted never credits it twice. A lesson counted automatically still offers `can_create_occurrence` to the direction.
- An automatically counted substitution is not locked: changing the decision or cancelling the absence reverses its hours once. One a person completed keeps `SUBSTITUTE_LOG_LOCKED`.
- `WeekSlotRead.counted_automatically` tells the screens which lessons the timetable counted. A settings request may carry `confirm_lesson_credit` (default false); it is accepted and has no effect yet. `409 lesson_credit_confirmation_required` (`error.context` with `lessons` and `minutes`, schema `LessonCreditConfirmation`) is reserved for turning the lesson logs off while past lessons would be counted.
- The dashboard insights return `lesson_logs_enabled`. With it off, the missing-log counts and the ranking are empty and the dashboard hides them.
- `GET /api/v1/members/me` carries `lesson_logs_enabled` and `lesson_approval_enabled`, so teacher screens read them without the administrator settings endpoint.
- Screens read the switches from `members/me` (`lessonSwitchesOf` in `frontend/src/features/operations/lessonApprovals.js`) and from `/config` (tab "Sumários e aprovação", `frontend/src/features/schoolConfig/LessonSwitchesSection.jsx`). A refused turn-off lists the waiting lessons and links to the approvals page. A `409 lesson_credit_confirmation_required` opens a confirmation dialog with the lessons and the time that would count (`lessonCreditOf`); confirming repeats the request with `confirm_lesson_credit: true`, cancelling saves nothing. A lesson with `counted_automatically` reads "Contada automaticamente" in the week grid and in `LessonLogModal`. The class page shows `hours_before_cronos` and `before_cronos_until` on each module.
- Approval off: the menu entry "Aprovação de aulas" is hidden and `/lesson-approvals` explains the setting. Lesson logs off: the lesson dialog offers only the absence, and the dashboard hides "Aulas dadas", "Sumários em falta" and the missing-logs ranking. Absences and their decisions work everywhere.

## States and Transitions

| From | To | Actor |
| :--- | :--- | :--- |
| no log, `REJECTED`, `OCCURRENCE` without decision | `SUBMITTED` | teacher ("Aula dada") |
| `SUBMITTED` | `SUBMITTED` | teacher (correction) |
| `SUBMITTED`, `REJECTED`, no log | `COMPLETED` | administrator (approval or "Aula dada") |
| `SUBMITTED` | `REJECTED` | administrator (rejection) |
| no log, `SUBMITTED`, `REJECTED` | `OCCURRENCE` | teacher or administrator (absence) |
| `COMPLETED` counted automatically | `OCCURRENCE` | teacher or administrator (late absence, logs off) |
| `OCCURRENCE` with decision | `REVOKED` | administrator (cancellation) |
| `REVOKED` | `COMPLETED` automatically | settlement, once the lesson has ended |

## Failure Modes

- A teacher cannot read or decide approvals: `403`.
- Saving `lesson_approval_enabled: true` while lesson logs are off returns `422 lesson_approval_requires_logs`.
- An item of another organization returns `404` and writes nothing.
- An existing lesson-log rule that fails during approval, for example `occurrence_active`, rolls back the whole request.
- A duplicate ledger source does not apply its delta twice.
- Reversed settlements retain their history. Debt cancellation validates the remaining balance after all settlement reversals.

## Verification Procedure

1. As a teacher, record "Aula dada" on a finished lesson. The grid shows "A aguardar aprovação".
2. As an administrator, open `/lesson-approvals`, reject the lesson with a reason, and check that the teacher sees it.
3. Send it again as the teacher, then approve it as the administrator.
4. Inspect progress and debt totals, and check that generation is available again.

## Source Map

- `backend/app/api/v1/endpoints/lesson_approvals.py`
- `backend/app/services/lesson_approval_service.py`
- `backend/app/scheduler/infrastructure/operations.py`
- `backend/app/scheduler/domain/eligibility.py`
- `backend/app/services/settings_service.py` (`_apply_lesson_switches`)
- `frontend/src/pages/LessonApprovals.jsx`
- `frontend/src/features/operations/lessonApprovals.js`
- `frontend/src/features/schoolConfig/LessonSwitchesSection.jsx`
- `frontend/src/pages/MyProgress.jsx`
- Tests: `backend/tests/integration/committed/test_lesson_approval.py`, `backend/tests/integration/committed/test_lesson_switches.py`, `backend/tests/integration/committed/test_module_progress.py`, `frontend/src/test/LessonApprovals.test.jsx`, `frontend/src/test/lessonApprovals.test.js`, `frontend/src/test/LessonLogModal.test.jsx`

## Related Documents

- [Lesson Approval tech spec](LESSON_APPROVAL_TECH_SPEC.md)
- [Lesson Execution](LESSON_EXECUTION.md)
- [Professional Education](../02_domain_model/PROFESSIONAL_EDUCATION.md)
