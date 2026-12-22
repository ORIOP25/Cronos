# Scheduler Engine Index

This section documents the Cronos scheduler v1: complete annual generation, adaptive repair, CP-SAT optimization, the global queue, proposal approval, and the test fixtures that validate them.

The scheduler v1 is active in production. The original execution plan and work breakdown (packages W00–W14) were removed once delivered; they remain in git history. Their binding product decisions now live in section 1.1 of the technical specification.

Administrators can configure ten schedule criteria with five priority levels per organization; an eleventh, finishing the modules early, is fixed at the top level. The scheduler records each proposal's measured values and, for updates, the published schedule's values. When construction cannot follow the configured priorities, the proposal warning reports that directly and does not say the fallback used recommended values. The [Schedule Priorities Tech Spec](SCHEDULE_PRIORITIES_TECH_SPEC.md) defines the settings, fallback behavior, metrics, and UI contract.

## Documents

- [SCHEDULER_V1_TECH_SPEC_V2.md](SCHEDULER_V1_TECH_SPEC_V2.md): Technical specification — product decisions, contracts, models, quality policy, queue, API and operations.
- [AVAILABILITY_PRIORITY_TECH_SPEC.md](AVAILABILITY_PRIORITY_TECH_SPEC.md) and [AVAILABILITY_PRIORITY_WBS.md](AVAILABILITY_PRIORITY_WBS.md): Priority to teachers and classes with little availability, Evitar and Preferencial in construction, and the per-teacher time proof.
- [SCHEDULE_PRIORITIES_TECH_SPEC.md](SCHEDULE_PRIORITIES_TECH_SPEC.md) and [SCHEDULE_PRIORITIES_WBS.md](SCHEDULE_PRIORITIES_WBS.md): School schedule priorities — eleven criteria with levels 0–4 in generation and updates.
- [SCHEDULE_PRIORITIES_ENGINEERING_LOG.md](SCHEDULE_PRIORITIES_ENGINEERING_LOG.md): How the weighted generator was built, calibrated and fixed — good and bad decisions, measurements per version, and the test process.
- [CONSTRUCTION_REFACTOR_TECH_SPEC.md](CONSTRUCTION_REFACTOR_TECH_SPEC.md) and [CONSTRUCTION_REFACTOR_WBS.md](CONSTRUCTION_REFACTOR_WBS.md): Construction refactor contract — private pass owners, frozen oracle, campaign profiles, update fixture and implementation slices.

## Engine

The composition root is `backend/app/scheduler/composition.py`. It exposes two use cases:

- `generate_schedule` (CompleteGeneration) builds a first, complete annual schedule.
- `repair_published_schedule` (AdaptiveRecovery) repairs an already published schedule after real execution, debt or planning changes.

The domain (`backend/app/scheduler/domain/`) is pure: no ORM, HTTP, Celery, CP-SAT or ambient clock. Infrastructure (`infrastructure/`) holds CP-SAT models, persistence, the queue and task dispatch. The independent validator `candidate_validation.py` recomputes every invariant from the snapshot and the materialized candidate; it never consults solver variables. Its version and typed violation codes are owned by [`candidate_validation.py`](../../backend/app/scheduler/domain/candidate_validation.py).

## Key behaviors

Lunch break (mandatory). A configured lunch rule is a mandatory continuous break inside its local window, per class and per teacher on active days. Separated gaps never sum; only one uninterrupted interval satisfies the rule. The validator enforces it with `LUNCH_BREAK_VIOLATION`, and the CP-SAT placement model builds lunch options. A partially configured lunch rule fails the snapshot with `LUNCH_CONFIGURATION_INCOMPLETE`. A teacher whose presence rule dispenses lunch may teach inside the window; classes always keep the rule, and all three routes (exact, constructive, recovery) apply the exemption.

Teacher presence. An optional per-teacher rule sets a minimum of hours and a maximum gap per presence, split at a free lunch choice when lunch is required and otherwise over the whole day. The validator reports `TEACHER_PRESENCE_VIOLATION`; the exact model enforces the same rule, and the annual plan keeps an editable weekly load at zero or at least the minimum. The construction places a lesson that leaves a minimum teacher's day short of the rule only together with the later lessons of that date that complete it; the recovery route prefers continuing an open presence. Both also reject a placement when the remaining weekly minutes cannot split into valid presences, using the longest presence possible on any grid day as an upper bound. Both return only a validated candidate or `None`, and `None` hands over to the exact search. The [recovery construction regression](../../backend/tests/unit/test_scheduler_recovery_construction_v1.py) repairs a baseline broken only by a newly added presence minimum through `CONSTRUCTIVE_RECOVERY`. The 48-class fixture accepts optional presence rules (`lab/typology.py` `build_typology_fixture`).

Presence admission. First generation and published-timetable updates both run prevalidation. Queue admission independently rejects `TEACHER_PRESENCE_IMPOSSIBLE` before creating a job when no available day can fit a teacher's minimum. The same pure check runs before either application use case starts search. It uses optimistic daily capacity, ignores competing resources and preserves the exemption for teachers with only protected demand; passing it does not prove feasibility. See [`impossible_presence_teacher_ids`](../../backend/app/scheduler/domain/teacher_presence.py).

Cancellation. Native annual, placement and room searches poll the cancellation request and call CP-SAT `StopSearch`. Construction checks cancellation at its boundaries. The interface keeps tracking the job and displays the pending cancellation until a terminal result arrives. If the worker disappears after a cancellation request, reconciliation records `CANCELLED`; an abandoned attempt without that request remains `FAILED / WORKER_STALLED`.

Per-class module values. `backend/app/scheduler/infrastructure/class_modules.py` is the one reader of the teacher, hours and order of each module of a class. An empty value in `class_subject_module` inherits the teacher of the class-subject link and the catalogue hours and order, so a school that sets nothing keeps its plan. The pure rule `backend/app/scheduler/domain/class_curriculum.py` shares the modules of a class subject between the assignments, one assignment per teacher. The owner of a module plans the hours of the class that earlier teachers did not give, and an earlier teacher keeps a closed requirement (`planned = false`) so the ledger stays replayable. A module with no minutes left for its owner makes no requirement. The projection plans only the selected modules of each link, with `sequence = order + 1`; a closed requirement moves to a free sequence when it meets a class order. An active link without a selected module fails the snapshot with `CLASS_SUBJECT_WITHOUT_MODULES`. The planning loaders treat the live selection, teachers, hours and order as authoritative between generations, so a change applies before the next projection. They close a retired or moved module at its executed minutes. `uq_curricular_requirement_sequence` is deferred, so one sync can swap the order of two modules. See `curriculum.py`, `progress.py`, and `backend/app/scheduler/domain/demand.py` `close_retired_modules`.

Readers of the per-class values. The dashboard class progress sums the credit of every assignment of a class subject and totals the hours of the class. `PreflightService` checks the teacher of each selected module (its own, or the link teacher) and names the class, the subject and the module in `INVALID_TEACHER_ASSIGNMENT`. `SchoolReadinessService` counts a link as competent only when the owners of its modules are competent too. The generation fingerprint adds the own teacher, hours and order of each selected module, and leaves empty values out, so a school that sets nothing keeps its digest. The class details, the teacher progress view, the teacher lists of references and history, and the check that a teacher is scheduled read the module teachers, hours and order of the class.

Inactive teachers. An assignment of a teacher whose membership is not active or who lacks `can_teach` stays in the snapshot (`PlanningSnapshot.inactive_teacher_ids`) for its past and protected lessons, while construction, recovery, annual and placement models skip it. Its residual minutes stay in `CandidateSchedule.unplaced` with cause `MODULE_WITHOUT_ACTIVE_TEACHER` in partial mode; without partial mode the outcome is `INFEASIBLE` with the same diagnosis. Editable future lessons are removed on update, and `validate_candidate` rejects a new lesson of that teacher with `INACTIVE_TEACHER` (`VALIDATOR_VERSION` `v10`). `PreflightService` reports `INVALID_TEACHER_ASSIGNMENT` as a `WARNING` for an inactive teacher or a module without a teacher, and keeps it a `BLOCKER` only when an active teacher does not teach the subject.

Changing the module values of a class. `class_service.update_class_subject` takes `modules`, a list of `module_id` with optional `teacher_id`, `required_minutes` and `order` (`ClassModuleValuesUpdate` in `schemas.py`). A field that is not sent stays; a field sent as `null` inherits again. The operation takes the school-year lock and then the state lock, validates everything, writes, and calls `sync_curricular_projection(keys=...)` for the class subject (and the member classes of a joint module) in the same transaction, only when a school year exists. The change event carries the own values, so the input and planning revisions change and a running generation sees the difference. The rules: a new owner is an active teacher of the school who teaches the subject (`teacher_inactive`, `teacher_competency_missing`); the hours cannot fall below the minutes the class has given of the module over all its assignments (`module_hours_below_given`, with `given_minutes` and `required_minutes`); the hours given plus the open debt that lies in the module cannot be more than the new hours either (`module_hours_below_debt`, which adds `debt_minutes`; `load_open_debt_by_module`), because the debt could not be recovered; the own order is on all selected modules or on none, and unique (`module_order_invalid`); a joint module has the same teacher and hours in every member class, an edit goes to every member, and a member that holds other values refuses the change (`joint_module_values_differ`). The order of a joint module belongs to the class, so an own order that puts the joint modules in another relative order than in the other member classes is refused with the same code (`validate_module_order_agrees`, also used when a group is created or updated); the message names the modules, not their ids. When every module moves to a teacher who has no assignment, the assignment itself moves; otherwise the old assignment closes at the minutes given and the new owner plans the rest. An assignment that left the plan is deleted only when no lesson, execution, debt, reservation or substitute block points at it. `keys` also makes the projection skip a class subject with no selected module instead of failing. Saving the module selection keeps the own values of the modules that stay. `class_progress_map` sums what each assignment gave of a module. Open debt follows the module (W05): `release_moved_debt` cancels, before the projection rewrites the requirements, the open minutes of a claim that lie in modules another teacher owns now, and `raise_moved_debt` raises them again after the projection on the new owner, with the same origin and origin date and the next revision of that origin. `project_with_moved_debt` runs release, projection and raise in that order; `update_class_subject` and the create and update of a joint group call it, so a new group teacher also receives the open debt of the member classes. A lesson planned for the former owner and approved after the move (W07) still counts in its own module on the assignment that gave it, while the class has hours left in it (`load_late_room`, used by `_planning_slice_credits` and `_completion_credits`), so the new owner plans that much less. A debt decided after the move goes to the current owner of the module of the lesson (`load_module_owners`).

Stability window. The stability window protects only an already-published schedule. The snapshot computes `protected_dates` only when an ACTIVE `SchedulerVersionV1` exists; a first generation has empty `protected_dates`. The window counts grid days, not calendar days, and always preserves executed and past lessons. A future lesson inside the window that a school or class closure, or a hard unavailability of its teacher, class or room, makes impossible is released: the snapshot removes it from the baseline, so its credit returns to the residual demand and the search places it after the window (`is_released_from_window` in `domain/capacity.py`). A missing settings row or a null window uses the default in `backend/app/core/task_keys.py`.

Internship flows. A class linked to an internship flow has no candidate period on the flow's start and end dates, both inclusive. Every construction and search route filters candidates through `eligible_periods`, so withdrawn hours are re-placed outside the flow. See [`domain/calendar.py`](../../backend/app/scheduler/domain/calendar.py) and `backend/tests/integration/committed/test_internship_flow_scheduling.py`.

Protected availability conflicts. Recovery checks hard availability against protected lessons before search.

Class day gaps. A class may keep one internal gap hour on a day, but two or more are forbidden at every slider level. Generation adds the excess term (`CLASS_DAY_EXCESS_UNIT`) to the T06 value of each option, and a same-day compaction step moves an edge lesson into an empty hour when the moved teacher gains no gap minutes and no Evitar minutes. Updates apply the same rules: the repair and the rebuild both get the excess term, and the compaction runs on both results before the choice. Each lesson it moves costs one `update_stability` change, so a move must gain more than that. In the weighted repair, a lesson never adds excess gap minutes to a class day, even when it is necessary. `class_day_gap_refused` in `infrastructure/construction_support.py` refuses such an option before the necessity check, so the lesson waits for another valid position. The final fill pass and the unweighted route do not apply the refusal. The rebuild route still applies only the excess term.

A conflict is proven infeasible because recovery must preserve those physical positions.
The generation panel asks the administrator to review availability or the protection window; it never moves protected lessons automatically.
The diagnosis includes the affected classes and subject. See `domain/diagnostics.py` `diagnose_protected_availability`.

Balanced classroom progression. Constructive priority favors subjects with less curricular progress and classes that have not started. Annual quotas are planned by `infrastructure/annual_model.py` `plan_annual_quotas`. Quality exposes `minimum_class_progress_per_mille` and `class_progress_spread_per_mille`.

Weekly pattern. The constructor remembers the first assignment and room used for each class, weekday and local grid interval. Repeating that assignment can compensate for one lesson of progress. Progress ties favor contiguous class and teacher lessons, then baseline intervals and assignments. The same room is preferred when available. These preferences never remove otherwise eligible resource combinations. Mandatory rules and simultaneous lesson capacity still apply; the pattern can change when resources or curricular progress require it.

Availability priority. For each period, construction ranks the options by the smallest availability among the teachers and classes that are on pace with their remaining lessons. A resource ahead of its pace loses that priority until the pace catches up, so the rule never advances lessons. Within the same priority, an option inside an Evitar block of its teacher or classes ranks after the others. The weekly pattern and progress keys follow. The first pass skips an Evitar block when its teacher or class could still fit its remaining lessons without it. If that skip refuses an option and the pass fails, one relaxed pass repeats the construction without the skip. A pass stops as soon as a teacher or class has more minutes left than eligible minutes ahead, because it can no longer finish; the first pass stops this way only after its first refusal, so the relaxed pass still follows. A weighted strict pass also stops after two consecutive weekly checks that show resources behind their linear pace by a minimum count and deficit (thresholds in `domain/availability_priority.py`), and the relaxed pass still follows. Adaptive recovery applies the same ranking to the editable future after it retains the valid published positions. The rules live in `domain/availability_priority.py`; see the [Availability Priority Tech Spec](AVAILABILITY_PRIORITY_TECH_SPEC.md) and decisions D32 and D33 above.

Room pass. After the construction or the recovery candidate, `infrastructure/room_assignment.py` `assign_rooms_by_period` gives each editable lesson its room by the class home-room policy, period by period, and never moves a time. Production routes apply it without a guard; the exact path keeps it only when the quality vector does not get worse. See [Class home room assignment](SCHEDULER_V1_TECH_SPEC_V2.md#class-home-room-assignment).

Adaptive recovery. The production route compares two validated candidates within the existing budget.
One retains valid published positions and fills missing credit at the earliest available capacity.
The other rebuilds the editable future using the published weekly reference and parallel curricular progress.
The global recovery vector chooses between completion impact, disruption, gaps and preferences.
Both candidates use current calendar, teacher availability, room eligibility and manually corrected execution.
If both constructions fail, placement search uses the remaining safety budget and stops at the first complete candidate.
The default route claims no optimality certificate.
Disabling `SCHEDULER_V1_STOP_AT_FIRST_COMPLETE` retains the existing master/detail optimization route.

Operational history. Logged `COMPLETED` and `OCCURRENCE` lessons remain visible across published versions.
Missed lessons contribute no planned credit, and completed lessons contribute through the execution ledger.
Future module slices are reprojected without moving frozen physical positions.
Manual ledger corrections never turn hypothetical future lessons into executed history.
New debt reservations use editable future lessons after the stability window.
Previously approved recovery reservations entering that window remain attached to their frozen lessons.
Planning a recovery never settles debt; actual execution does.
Future logged history reserves its class, teacher and room intervals during search and independent validation.
History remains outside planned credit. Approval cannot add a lesson over those reserved intervals.
Snapshots exclude recovery reservations for closed debt claims. Recording an execution or annulling debt reduces or deletes the active version's reservations above the open debt (`release_excess_reservations`); superseded versions retain their original reservation history.

Class module selection. `infrastructure/curriculum.py` `sync_curricular_projection` projects one `curricular_requirement` per selected module of each class/subject link, with `sequence = module.order + 1`. A module deselected with execution credits keeps a `planned = false` row; a module deselected without credits is deleted. An active link (teacher assigned, in range and not archived) without a selected module raises `CLASS_SUBJECT_WITHOUT_MODULES`. `infrastructure/progress.py` `load_planning_requirements` loads every row, reproduces the history with the catalogue minutes, and applies `close_retired_modules`: a retired module with executed minutes is closed at those minutes and receives no new credit. The snapshot, dashboard, grid changes and progress readers use this planning view. Deselecting a module also annuls its open debt before the selection is saved (`annul_retired_module_debt` in `backend/app/scheduler/infrastructure/occurrences.py`). The annulment is a negative debt revision, and re-selecting does not restore it.

Joint lessons. A joint group with one teacher per module splits by teacher: each teacher gets their own units, parallel to the units of the other teachers, and a teacher who has the modules of only one member class plans them as `A` units. Joint modules compare by hours and relative order, and the minutes given by every teacher of the class count towards the full hours. `domain/teaching_units.py` `build_teaching_units` splits class assignments into teaching units: an unsplit `A` unit, separate-segment `S` units, shared joint-segment `J` units, and per-class deficit `D` units. Joint modules credit every member class with the joint progress, and a class behind gets a `D` unit whose requirement is that progress. Units carry strict stage-to-stage precedences, per-member eligibility and a shared room. Construction (`infrastructure/constructive.py`) and recovery (`infrastructure/recovery_construction.py`) only start a unit after its predecessors finish. A `D` unit is an ordinary residual unit and uses the same priority every open debt uses; it needs no `teaching_unit_key` on the snapshot. A single joint unit left without any eligible shared period is diagnosed as `JOINT_NO_COMMON_TIME` in `domain/diagnostics.py`; complete generation carries the code on the result stop reason and the diagnostic message, and the search outcome uses the same message. General infeasibility, cancellations and interrupted searches keep their generic diagnosis. `lab/typology.py` `build_joint_typology_fixture` builds the joint family (general subjects shared, technical subjects separate).

Updating after a module changed teacher. `snapshot.py` `load_snapshot` keeps the published lessons that started before `now` with the teacher recorded on them; a later lesson of a former teacher keeps its slot, inside the stability window too, and passes to the current teacher of its unit (`hand_over_future_lessons` in `domain/candidate.py`; `ScheduledLesson.teacher_id`, W06). It is released only when that teacher cannot take it: another lesson of the same teacher at that time (two such lessons that collide keep the earlier one), or a hard unavailability (`is_released_from_window`). A lesson whose modules now belong to two teachers fits no single unit, so the rule of W23 applies: it is released, and nothing can fill its slot inside the window. A started lesson never changes module or teacher: `_unit_of_lesson` links it by its unit key only while that unit still holds all its modules, otherwise to the one unit that holds them all, and to none when they are split (it stays as it was). `persist_proposal` writes a lesson with a recorded teacher on that teacher's assignment of the same class and subject (`_sibling_assignments`), so a log made after the module moved credits the teacher who gave the lesson (W07). An assignment left without modules leaves the plan instead of failing the snapshot: its logged lessons stay as history, its later lessons are released, and a past lesson that nobody logged, in an assignment whose hours are closed, becomes history without credit (`split_uncredited_lessons` in `domain/candidate.py`; W22). A past unlogged lesson with a slice of a module its assignment no longer holds is history without credit too, and keeps its slices. The same holds for a started lesson that no unit plans any more: the snapshot passes it to `_split_version_history` as a retired lesson, so it is kept and warned about once (R43). Each such lesson adds one `PAST_LESSON_WITHOUT_CREDIT` entry to `SnapshotBundle.warnings`, which `recovery_proposal_payload` copies to `metrics["warnings"]` and the proposal shows as `warnings` (the proposal panel shows them once, with the count); it is outside the snapshot, so the digest does not change. A published lesson whose `teaching_unit_key` no longer exists is linked to the unit with the same classes and modules (`load_version_lessons`, W23). A lesson that cannot be linked and has no log is released; only a protected multi-class one raises `JOINT_PUBLISHED_LESSONS_CONFLICT`. The snapshot still reads these links with the queries it already made, so the number of queries does not grow with the number of modules.

Compact resource exclusivity. `infrastructure/placement_model.py` `_add_resource_exclusivity` adds at most one option per resource and period with `AddAtMostOne`, grouped by equal interval. It merges only partially overlapping groups and never groups that overlap only through transitivity, so the ends of an overlap chain stay available. It is used for class, teacher and room exclusivity and during room optimization. This replaced pairwise constraints to avoid `OOM`.

Availability marks. `_preference_unavailability` in `infrastructure/snapshot.py` turns the teacher and class grids into hard and soft unavailability, with the rule of `domain/availability_marks.py`. For a teacher or class that saved a grid, an empty block is hard, Adicionais and Cargos are soft, and Aulas weighs nothing; without a saved grid every block is free. "Evitar" in this guide is the soft block. A teacher with a two-week alternation reads week 1 or 2 from the date and the teacher's start date. The lunch time a teacher chose for a day is hard, and that day the school lunch window does not apply to that teacher. Preflight warns about a teacher without a grid, with fewer marked hours than the weekly pace, or without marks in a building where the teacher has classes.

Buildings. The building of a class depends on the date (`PlanningSnapshot.class_building_on`), and so do its periods and rooms (`domain/capacity.py` `rooms_for`). `domain/travel.py` allows a teacher one building change per day, with the school travel time between the two lessons, and counts the trip as busy for the lunch break. The validator reports `TRAVEL_VIOLATION`; unplaced hours carry `TRAVEL_BETWEEN_BUILDINGS`. With several buildings, `_stored_grid_buildings` gives each stored lesson the grid building of its room (a venue without a grid follows the class), so a class or room that moved later makes a future lesson invalid. With one building, periods stay untagged. An `Unavailability` with a building is a mark of that building's timeslot: hard blank, Adicionais, Cargos and preferred coverage count only there. A physical fact (lesson, reservation, teacher constraint, lunch, protected role, meeting) has no building (`Unavailability.physical`) and counts in every building, whatever the hour grid.

Roles. Protected role blocks and meetings forbid teaching. Roles that are not protected cap the teaching minutes of each ISO week (`domain/role_capacity.py`, `PlanningSnapshot.weekly_teaching_cap`): the validator reports `ROLE_CAPACITY`, and the annual and placement models and the constructive routes respect the cap. When the placement search splits an ISO week between two windows, the first window can use the cap that the second one needs.

Proven capacity diagnostics. `aggregate_capacity_check` in `domain/capacity.py` also returns `class_deficits`. The class deficit is the class-wide lower bound when the union of the class's eligible periods cannot hold its total residual demand. `diagnose_capacity` emits `INSUFFICIENT_CLASS_TIME` with scope `CLASS:{id}`. The same pass also returns `teacher_deficits`: a teacher's demand minus the union of the eligible periods of its assignments, counted once. A teacher appears only when that shortage is larger than the shortages of its own assignments. `diagnose_capacity` emits `INSUFFICIENT_TEACHER_TIME` with scope `TEACHER:{id}`. `generate_complete` and adaptive recovery return these diagnoses. An `INFEASIBLE` job stores them in `scheduler_job_v1.diagnostics_json`, and `GET /jobs/{id}` returns one entry per affected class or teacher.

## Queue and workers

Jobs run through Celery with a single global executor. `backend/app/scheduler_v1_worker.py` registers the task `scheduler.v1.run_next_job`; `backend/app/scheduler_recovery_worker.py` registers `scheduler.v1.supervise`, scheduled every 60 seconds. The supervisor reconciles abandoned attempts and wakes the executor when work waits.

Configuration in `backend/app/config.py`:

| Setting | Default |
| :--- | :--- |
| `SCHEDULER_V1_JOB_TIMEOUT_SECONDS` | `900` |
| `SCHEDULER_V1_HEARTBEAT_SECONDS` | `5.0` |
| `SCHEDULER_V1_ABANDONED_SECONDS` | `120` |
| `SCHEDULER_V1_NUM_WORKERS` | `1` |
| `SCHEDULER_V1_STOP_AT_FIRST_COMPLETE` | `True` |

Job lifecycle, queue, claim and heartbeat live in `infrastructure/jobs.py`; proposal persistence, approval and rejection in `infrastructure/proposals.py`; lesson logs and occurrences in `infrastructure/operations.py`; the progress ledger in `infrastructure/progress.py`; snapshot loading in `infrastructure/snapshot.py`; master/detail search in `infrastructure/search.py`; diagnostics and cgroup memory in `infrastructure/diagnostics.py`.

## API

Endpoints under `/api/v1/scheduler` (`backend/app/api/v1/endpoints/scheduler.py`):

| Operation | Contract |
| :--- | :--- |
| `GET /status` | State, eligibility reasons and current proposal. |
| `POST /generate` | Manual, idempotent request; returns `202` and the job; admin only. |
| `GET /jobs/{job_id}` | Phase, result, summary and proven per-class and per-teacher diagnostics. |
| `POST /jobs/{job_id}/cancel` | Idempotent cancellation. |
| `GET /drafts/current` | Current pending proposal. |
| `GET /drafts/{proposal_id}/diff` | Physical changes and modular updates, separated. |
| `POST /drafts/{proposal_id}/approve` | Atomic approval with revalidation. |
| `POST /drafts/{proposal_id}/reject` | Audited rejection. |

## Progression

`GET /api/v1/progression` is the read-only progression report for administrators.
[`domain/progression.py`](../../backend/app/scheduler/domain/progression.py) owns the pure pace, weeks and risk rules.
[`progression_service.py`](../../backend/app/services/progression_service.py) loads the active school-year state, executed minutes and published demand.
[`endpoints/progression.py`](../../backend/app/api/v1/endpoints/progression.py) exposes the report.
It lists per-class risk (`ON_TRACK`, `NEEDS_EXTENSION`, `DOES_NOT_FIT`), required weekly pace, subjects and modules, and one row per active teacher with joint lessons counted once.
Executed minutes come from the counted lesson credits ([`load_executed_minutes`](../../backend/app/scheduler/infrastructure/progress.py)); without an active version the report is an estimate.
Progression never starts a generation or changes state.

## Test fixtures and verification

The retained `backend/app/scheduler/lab/` modules build deterministic minimal, scale, annual, recovery, and typology fixtures.
Unit tests use those fixtures to verify the actual engine and independent validator.
Historical campaign commands, JSON corpora, matrix reports, and stored-candidate revalidation tools were removed.
The joint family (`lab/typology.py` `build_joint_typology_fixture`) shares the general subjects of each course and keeps the technical subjects separate. Its `backend/tests/unit/test_joint_lesson_lab.py` pilot runs the constructive route against the no-joint peer at 48 classes.

Run maintained checks through the root runner:

```text
node scripts/test.mjs critical --scope backend
node scripts/test.mjs integration
node scripts/test.mjs capacity-smoke
```

The 48-class correctness regression lives in `backend/tests/unit/test_scheduler_typology_v1.py`.
It uses the configured 900-second safety budget and validates the first complete candidate.
The `fast` profile skips it; the `e2e-runtime` CI job runs it.

## Current limitations

- `solve_placement` refuses a scope whose estimated option variables exceed `MAX_PLACEMENT_VARIABLES` in [`placement_model.py`](../../backend/app/scheduler/infrastructure/placement_model.py) and returns `INCONCLUSIVE` with `scheduler_v1_model_too_large`. The estimate tracks the built variable count, and the [memory audit](../09_ops_observability/SERVER_MEMORY_AUDIT_2026-10-18.md#implementation-status) records the measurements behind the cap. The cap is not derived from the container limit, and it does not bound native solver memory or interrupt construction internally.
- A generation that stops at the safety limit reports quality `NOT_MEASURED`; this is not proof of impossibility.
- There is no rollback to a legacy engine; recovery uses only compatible v1 artifacts.
- After a data reset, local identity is rebuilt on the first admin login through session bootstrap.
