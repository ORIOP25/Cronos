---
name: cronos-operations
description: Cronos operational workflows skill. Use for lesson logs (Sumários), teacher absences and occurrences (Faltas), substitutions, per-lesson approval (Aprovação de aulas), hour debt, and module progress. Not for cloud or infrastructure operations; use cronos-infra for those.
---

# Cronos Operations

Load `cronos-backend` or `cronos-frontend` too, for the side that you change.

## Start here

- Lesson logs: `PUT /api/v1/schedule/lessons/{id}/log` and `/operational-blocks/{id}/log` in `backend/app/api/v1/endpoints/schedule.py`, implemented in `backend/app/scheduler/infrastructure/operations.py` (`record_lesson_log`, `record_operational_lesson_log`).
- Occurrences: `backend/app/api/v1/endpoints/occurrences.py` -> `backend/app/scheduler/infrastructure/occurrences.py` (`update_occurrence`, `cancel_occurrence`, `get_debts`).
- Lesson approval: `backend/app/api/v1/endpoints/lesson_approvals.py` -> `backend/app/services/lesson_approval_service.py`; teacher submission is `requires_approval=True` in the two log functions above.
- Debt and progress rules: `backend/app/scheduler/domain/debt.py`, `backend/app/scheduler/infrastructure/progress.py`.
- Frontend hooks: `frontend/src/features/operations/data.js`. Pages: `Occurrences.jsx` (`/absences`), `LessonApprovals.jsx` (`/lesson-approvals`), `MySchedules.jsx`, `MyProgress.jsx`.

## Reference implementation

- Pure rule plus test: `backend/app/scheduler/domain/lesson_time.py` with `backend/tests/unit/test_lesson_time_rule.py`.
- Thin endpoint: `backend/app/api/v1/endpoints/occurrences.py`.
- Frontend pure helper: `frontend/src/features/operations/lessonApprovals.js` with `frontend/src/test/lessonApprovals.test.js`.

## Minimal proof

- `node scripts/test.mjs fast --compact --scope backend -- -k "debt or progress or lesson_time"` for rules.
- `node scripts/test.mjs integration --compact -- -k "occurrences or lesson_approval or progress"` for service changes.
- `node scripts/test.mjs e2e --project app --compact` covers `frontend/e2e/operations/weekly-operations.spec.js`; `node scripts/test.mjs e2e --project isolated --compact` covers `absence-period.spec.js`.

## Invariants

- A pending occurrence creates no debt and no execution. Only `GAP` or `SUBSTITUTED` decisions create debt.
- A lesson can be executed only at or after its end time (`lesson_time.execution_allowed`).
- Occurrence decisions use optimistic versioning; a stale version returns `409 OCCURRENCE_STALE_VERSION` with no partial effect.
- A teacher's "Aula dada" stores `SUBMITTED` and credits nothing. Only an administrator approval (`COMPLETED`) counts for progress, debt, and scheduler history.
- Generation and grid changes are blocked (`PENDING_REVIEWS`) while a lesson is `SUBMITTED` or a reported absence has no decision.
- Execution and debt history is append-only; settlement is oldest-origin-first and never exceeds the claim.

## Pitfalls

- An occurrence `id` is the `scheduler_lesson_log_v1.id`, not the lesson id. The list item also carries `lesson_db_id`.
- `PENDING` for a v1 lesson means "no log row"; the v1 table rejects the value.
- `SUBMITTED` and `REJECTED` rows exist in both log tables. A reader that tests `log is None` to mean "not registered" must also treat these states correctly.
- `week_schedule` in `operations.py` returns about 30 keys that `WeekGrid` and `LessonLogModal` read. Renaming one breaks the UI.
- `Occurrences.jsx` and `LessonApprovals.jsx` are embedded in the tutorial. Run the tutorial tests after changing them.
- `frontend/src/test/MyProgress.test.jsx` covers `MyProgress.jsx`. Update it when you change the page.

## Done when

- The proof above passed and the pull request names it.
- The guides below describe any changed rule or state.

## Documentation

- [Lesson Execution](../../../documentation/04_operational_features/LESSON_EXECUTION.md)
- [Occurrences and Substitutions](../../../documentation/04_operational_features/OCCURRENCES_AND_SUBSTITUTIONS.md)
- [Lesson Approval and Progress](../../../documentation/04_operational_features/LESSON_APPROVAL_AND_PROGRESS.md)
- [Occurrence Reconciliation](../../../documentation/09_ops_observability/OCCURRENCE_RECONCILIATION.md)
