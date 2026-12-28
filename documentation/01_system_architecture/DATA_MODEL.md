# Data Model

## Purpose

This document maps the main PostgreSQL tables, relationships, and tenant boundaries.

## Intended Reader

This document targets backend engineers and database administrators.

## Prerequisites

Read [System Architecture](SYSTEM_ARCHITECTURE.md) and [Security and Tenant Isolation](../08_security_quality/SECURITY_AND_TENANT_ISOLATION.md).

## What the System Does

Cronos stores school, identity, scheduling, execution, progress, and audit data in PostgreSQL.
Tenant-owned tables carry `organization_id` and use forced row-level security.
The scheduler v1 tables store curricular assignments, requirements, execution, debt, versions, lessons, and proposals.

## Why the Behavior Exists

Explicit tenant keys support scoped foreign keys, audit queries, and database-enforced isolation.
Separate operational records preserve what the schedule planned and what the school executed.
Separate scheduler v1 records preserve curricular demand, execution evidence, debt, and version history.

## Components and Ownership

| Area | Tables or source |
| :--- | :--- |
| Identity | `organization`, `user`, `organization_membership`, `teacher` |
| Access audit | `member_access_operation`, `clerk_webhook_event` |
| Legal evidence | `organization_legal_acceptance` |
| Curriculum | `course`, `class`, `subject`, `module`, `course_subject_link`, `teacher_subject_link`, `class_subject_link`, `class_subject_module` |
| Joint lessons | `joint_lesson_group`, `joint_lesson_group_member`, `joint_lesson_group_module` |
| School imports | `school_import` |
| Resources | `room`, `room_type`, `timeslot`, `grid_version`, `availability`, `class_availability` |
| School rules | `school_rule`, `school_rule_target`, `building_lunch_turn` |
| Student groups | `student_group`, `student_group_class`, `scheduler_group_lesson_v1` |
| School calendar | `organization_settings`, `organization_grid_settings`, `school_calendar_event`, `school_calendar_event_class` |
| Scheduler lifecycle | `scheduler_school_year`, `scheduler_school_year_state`, `scheduler_state_version_events` |
| Operational records | `lesson_occurrence`, `operational_schedule_block` |
| Execution | `lesson_log`, `progress_ledger_entry` |
| Scheduler v1 curriculum | `curricular_assignment`, `curricular_requirement` (`planned`), `curricular_execution`, `curricular_execution_credit`, `curricular_debt`, `curricular_debt_revision`, `curricular_debt_settlement` |
| Scheduler v1 schedule | `scheduler_version_v1`, `scheduler_lesson_v1`, `scheduler_lesson_slice_v1`, `scheduler_recovery_reservation_v1`, `scheduler_lesson_log_v1`, `scheduler_job_v1`, `scheduler_proposal_v1` |
| Definitions | `backend/app/models.py` and `backend/app/scheduler/infrastructure/models.py` |

`class_subject_module` marks the modules selected on a class/subject link. Its primary key is `(organization_id, class_subject_link_id, module_id)`, and forced row-level security isolates the tenant. The migration `0002_class_subject_modules` fills every existing link with all its subject modules. Migration `0013_class_module_values` adds three optional columns to it: `teacher_id`, `required_minutes` and `order`. An empty value inherits the link teacher, the catalogue hours or the catalogue order. The foreign key to the teacher has the index `ix_class_subject_module_organization_id_teacher_id`, like the foreign key to the module. `cronos_app` can `UPDATE` this table. A teacher chosen for one module counts as a reference to that teacher, so the teacher has history and cannot be removed while the class link applies.

`scheduler_lesson_v1.teacher_id` is the teacher recorded on a lesson when its timetable was generated. A later change of teacher on the class subject does not change it. The column is `NOT NULL` since migration `0014_school_import`, which first filled any remaining empty value from the assignment. Readers still use `LESSON_TEACHER_ID` in `scheduler/infrastructure/models.py`. `curricular_assignment` is unique by class, subject and teacher, so one class subject can have several teachers. `uq_curricular_requirement_sequence` is deferred to the end of the transaction, so a transaction can swap the order of two modules.

An edit by hand changes the active version in place. Migration `0027_manual_lesson_edits` lets `cronos_app` update only `school_date`, `starts_at`, `ends_at` and `room_id` of `scheduler_lesson_v1`, and delete a lesson and its slices. The teacher, the assignment, the key and the credit stay immutable. `source_lesson_id` becomes empty when the lesson it points to is removed.

Migration `0014_school_import` gives `class`, `room`, `subject` and `class_subject_link` an optional `external_code` (at most 50 characters, never blank): the code that the school's other system (eSchooling) uses. On `class_subject_link` it overrides the subject code for that class only. A class or room code is unique per school among non-archived rows (`uq_class_external_code`, `uq_room_external_code`); an archived row does not hold its code, so un-archiving it while another live row has the code fails at the database. Subject and link codes may repeat. A blank value is stored as null. A code does not enter any scheduler snapshot, so editing only a code never changes the scheduler state version. `school_import` records each school plan workbook that was loaded: kind, file name, SHA-256, totals, school year, the membership that loaded it and the time. `cronos_app` can only `SELECT` and `INSERT` it, under forced row-level security, and the privacy export and erasure list it (`PRIVACY_TABLES`).

`curricular_requirement.planned` is `false` for a retired module that keeps executed history; see [Professional Education](../02_domain_model/PROFESSIONAL_EDUCATION.md).

`room_type` is the school-owned catalogue for room and subject types. Its uniqueness, row-level security, seed values, and organization-scoped references are defined by `backend/alembic/versions/0006_room_types.py` and `backend/app/services/room_type_service.py`. Both `room.room_type_id` and `subject.room_type_id` are required references; the legacy enum columns have been removed. See [School Configuration](../02_domain_model/SCHOOL_CONFIGURATION.md).

`class.home_room_id` is the room a class keeps when a lesson does not need its own room; null means Automática. Migration `0007_class_home_room` adds it as a nullable column with the composite foreign key `(organization_id, home_room_id)` to `room (organization_id, id)`, without cascade. Removing a room clears the column of its classes in the same transaction (`class_service.clear_home_room`), so the database never refuses the removal.

`joint_lesson_group` is one joint lesson: a subject, its member class/subject links and its joint modules. `joint_lesson_group_member` has primary key `(organization_id, class_subject_link_id)`, so a link belongs to at most one group. `joint_lesson_group_module` has primary key `(organization_id, group_id, module_id)`. The member and module foreign keys do not cascade, so the database refuses removing a link or module that a joint lesson uses. The migration `0004_joint_lesson_groups` creates the three tables and adds `scheduler_lesson_v1.teaching_unit_key` (backfilled as `A:{assignment_id}`); the lesson identity becomes `(version_id, stable_key, assignment_id)` so sibling lessons of a joint lesson share a `stable_key`. See [Professional Education](../02_domain_model/PROFESSIONAL_EDUCATION.md).

`teacher` carries the presence rule: `lunch_required`, `minimum_presence_hours` and `maximum_presence_gap_hours` (migration `0005_teacher_presence`). The two hour columns are both null or both set. See [School Configuration](../02_domain_model/SCHOOL_CONFIGURATION.md).

Migration `0012_teacher_process_number_and_lesson_switches` adds `teacher.process_number` (optional text up to 40 characters, non-blank, unique per organization), allows `organization_membership.account_id` to be nullable for `scheduler_only` members (`ck_membership_account_required`), and adds `organization_settings.lesson_logs_enabled` and `organization_settings.lesson_approval_enabled` (both default `true`, with `ck_org_settings_logs_off_approval_off` enforcing that approval cannot be on when logs are off).

Migration `0024_convert_constraints` turned the rows of the old table `constraint` into school rules, or into availability marks when they were preferred hours. Migration `0025_drop_constraint` dropped the empty table and its `constrainttype` enum.

`school_rule` is a rule with dates written by the school and `school_rule_target` names whom it concerns: one row per teacher, class, subject, module, course, room or building (migration `0020_school_rules`). Weekdays count from Monday as 0. Deleting a resource deletes only its target row; `school_rule.target_count` keeps the saved number, so a rule that lost a target counts as to confirm and never widens. `backend/app/scheduler/domain/school_rules.py` owns vigency, state and validation. The rules API writes these tables and `infrastructure/rule_translation.py` turns them into engine input.

`student_group` joins some students of several classes with one teacher, one room and weekly minutes (migration `0023_student_groups`). `student_group_class` stores only the number of students per class, never names. A linked `subject_id` means the linked classes have that subject at the same time. Teacher, room and subject cannot be deleted while a group uses them; deleting a class removes its row and `student_group.class_count` keeps the saved number. `scheduler_group_lesson_v1` holds published group lessons, append-only and without module or credit; nothing writes to it yet. The student group API writes the first two tables; the engine does not use groups yet. Groups enter the generation fingerprint without their names.

Migration `0021_class_hour_rules` adds the class hour limits (null means no limit) and the short day fields (off by default) to `organization_grid_settings`, the table `building_lunch_turn`, and the optional `scheduler_version_unplaced_v1.cause_detail` (a rule sentence or a room name). No schedule generation reads the limits or the lunch turns yet.

Migration `0022_subject_blocks_room_equip` adds the block limits (null means no rule) and the flags `is_technological`, `block_single_shift`, `is_concentrated` and `requires_computers` to `subject`, `room.computers`, and the table `room_course` (the courses a room prefers). No schedule generation reads them yet.

`organization_settings.schedule_priorities` is a nullable JSONB column (migration `0008_schedule_priorities`); null means the default priorities. See [School Configuration](../02_domain_model/SCHOOL_CONFIGURATION.md).

`organization_settings.public_timetable_enabled` (default `false`) and the unique `public_timetable_token` hold the public class timetable link (migration `0010_public_class_timetable`). The `app_security.resolve_public_timetable_organization` function resolves a token to its organization without a tenant context. See the [Public Class Timetable Tech Spec](../02_domain_model/PUBLIC_CLASS_TIMETABLE_TECH_SPEC.md).

`organization_settings.free_rooms_enabled` (default `false`) and the unique `free_rooms_token` hold the separate public free rooms link (migration `0028_free_rooms_link`). The `app_security.resolve_free_rooms_organization` function resolves a token to its organization without a tenant context. `app_security.deactivate_organization` turns both public links off.

`lesson_log` and `scheduler_lesson_log_v1` carry `reviewed_at`, `reviewed_by_membership_id` and `rejection_reason` (migration `0009_lesson_approval`). The migration dropped `teacher_weekly_timesheet`. Both tables also carry `counted_automatically` (`NOT NULL`, default `false`, migration `0015_counted_automatically`): the lesson was counted by the timetable of a school without lesson logs, not recorded by a teacher. See [Lesson Approval and Progress](../04_operational_features/LESSON_APPROVAL_AND_PROGRESS.md).

## Data or Request Flow

```mermaid
erDiagram
    ORGANIZATION ||--o{ ORGANIZATION_MEMBERSHIP : contains
    USER ||--o{ ORGANIZATION_MEMBERSHIP : owns
    ORGANIZATION ||--o{ COURSE : offers
    COURSE ||--o{ CLASS : groups
    CLASS ||--o{ CLASS_SUBJECT_LINK : assigns
    CLASS_SUBJECT_LINK ||--o{ CLASS_SUBJECT_MODULE : selects
    SUBJECT ||--o{ MODULE : orders
    SCHEDULER_LESSON_LOG_V1 ||--o{ OPERATIONAL_SCHEDULE_BLOCK : creates
    OPERATIONAL_SCHEDULE_BLOCK ||--o| LESSON_LOG : logs
    MODULE ||--o{ PROGRESS_LEDGER_ENTRY : measures
    CURRICULAR_ASSIGNMENT ||--o{ CURRICULAR_REQUIREMENT : requires
    CURRICULAR_ASSIGNMENT ||--o{ CURRICULAR_DEBT : owes
    SCHEDULER_VERSION_V1 ||--o{ SCHEDULER_LESSON_V1 : contains
    SCHEDULER_LESSON_V1 ||--o| SCHEDULER_LESSON_LOG_V1 : executes
```

1. A membership selects an organization tenant.
2. Curriculum and resources define scheduler input.
3. A generation job stores a snapshot and produces a proposal.
4. Approval promotes the proposal to an active version and its lessons.
5. Logs and occurrences produce ledger deltas and recovery evidence.

## Contracts and Invariants

- `organization_id` scopes tenant-owned rows.
- A database created on the removed pre-baseline chain cannot upgrade. Run `alembic downgrade base` with the previous code first; see the [Deployment Runbook](../09_ops_observability/DEPLOYMENT_RUNBOOK.md#migration-baseline-and-reset-rule).
- Cross-tenant foreign keys use organization-scoped constraints where required.
- Module `required_minutes` is positive.
- `class_availability` stores only a level different from Neutral; a missing row means Neutral.
- `scheduler_job_v1.diagnostics_json` stores the proven diagnostics of a job that found no schedule.
- `class_subject_module` holds one row per selected module of a class-subject link.
- `curricular_requirement.planned` is true for a planned module and false for a retired module with history.
- Ledger entries use an idempotency key and cannot contain zero deltas.
- Occurrence revisions preserve active history and support explicit revoke operations.
- Application queries run under the `cronos_app` role with `NOBYPASSRLS`.
- Row-level security is enabled and forced on tenant tables.
- The `app_security` schema owns `SECURITY DEFINER` helper functions.

## States and Transitions

- Generation strategies are `COMPLETE_GENERATION`, `ADAPTIVE_REPAIR`, or `GRID_CHANGE`.
- Generation triggers are `FIRST_GENERATION`, `EXPLICIT_DEBT`, `SCHEDULER_CHANGE`, `MIXED`, or `GRID_CHANGE`.
- Scheduler v1 jobs in `scheduler_job_v1` use `QUEUED`, `RUNNING`, `VALIDATING`, `SUCCEEDED`, `CANCELLED`, `STALE`, `FAILED`, `INFEASIBLE`, or `INCONCLUSIVE`.
- Scheduler v1 proposals in `scheduler_proposal_v1` use `PENDING`, `APPROVED`, `REJECTED`, `STALE`, or `SUPERSEDED`.
- Scheduler v1 versions in `scheduler_version_v1` use `CANDIDATE`, `ACTIVE`, or `SUPERSEDED`.
- Scheduler v1 lesson logs use `COMPLETED`, `OCCURRENCE`, or `REVOKED`.
- `scheduler_lesson_log_v1.withdrawn_at` records an internship-flow withdrawal without deleting the published lesson.
- `LessonOccurrenceStatus` uses `GIVEN`, `GAP`, `SUBSTITUTED`, or `REVOKED`; NULL means open.
- The API maps occurrences to `OPEN_PENDING`, `DECIDED_GIVEN`, `DECIDED_GAP`, `DECIDED_SUBSTITUTED`, or `REVOKED`.
- `lesson_log` uses `PENDING`, `COMPLETED`, or `OCCURRENCE`.
- Lesson logs add `SUBMITTED` (waiting for the administrator) and `REJECTED` (returned with a reason). Only `COMPLETED` counts as executed.
- Grid versions use `PENDING`, `ACTIVE`, or `REJECTED`.
- Scheduler state change scopes are `FUTURE_IMPACTING`, `PAST_ONLY`, `NO_OP`, or `INACTIVE_RESOURCE`.
- Room types are school-owned `room_type` rows, not an enum (see the `room_type` note above).
- Calendar event types are `national_holiday`, `school_break`, `exam_period`, `other`, or `internship_flow`.
- Membership lifecycle states are `active` or `archived`.
- Membership access states are `none`, `pending_invite`, `invite_expired`, `active`, `blocked`, or `sync_error`.
- Teacher access modes are `platform` or `scheduler_only`.
- Membership capabilities are `teacher` or `admin`.
- Foundation states are `NOT_STARTED`, `IN_PROGRESS`, or `COMPLETED`.
- Clerk webhook events use `received`, `processing`, `processed`, `ignored`, `retryable_failed`, `sync_error`, or `dead_letter`.

## Failure Modes

- A foreign-key or scoped-key violation rejects inconsistent data.
- A missing tenant context hides rows and rejects writes.
- Migration drift fails `alembic check`.
- Trigger or RLS drift fails the database audit scripts.

## Verification Procedure

1. Run `docker compose --profile maintenance run --rm db-maintenance` to apply migrations with the migrator role.
2. Run the migration drift, trigger audit, and integrity audit checks from the [Command Reference](../00_getting_started/COMMAND_REFERENCE.md#backend-checks-outside-the-runner).
3. Run `node scripts/test.mjs integration` for the tenant isolation tests.

## Source Map

- ORM models: `backend/app/models.py`
- Scheduler v1 models: `backend/app/scheduler/infrastructure/models.py`
- Schemas: `backend/app/schemas.py`
- Migrations: `backend/alembic/versions/` holds the baseline `0001_scheduler_v1_baseline`, a PostgreSQL 18 SQL schema dump, and the linear chain that stacks on it, one revision per feature after the baseline (for example `0002_class_subject_modules` and `0010_public_class_timetable`). The directory owns the full list.
- RLS tests: `backend/tests/contracts/test_rls_database_policies.py`
- Integrity tests: `backend/tests/integration/committed/test_tenant_isolation_complete.py`

## Onboarding Data Contract

The onboarding lifecycle uses tenant-scoped records and explicit state fields.

| Record | Important fields | Integrity rule |
| :--- | :--- | :--- |
| `organization` | `foundation_status`, `foundation_completed_at`, `first_real_schedule_approved_at` | A completed Foundation requires `foundation_completed_at`; the first real approval requires a completed Foundation. |
| `organization_foundation_draft` | `organization_id`, `version`, `current_step`, JSONB `payload_json`, `updated_by_membership_id` | One draft exists per organization. `version` is positive and increases on each accepted write. |
| `organization_legal_acceptance` | Legal entity, representative, immutable membership-id snapshot, terms version, DPA version, privacy version, server timestamp | One append-only acceptance exists per organization and current document triple. RLS limits reads and inserts to the active tenant; the organization FK is restrictive so evidence is never cascaded away. |

Foundation settings and generated timeslots are written in the same completion unit of work.
The API database dependency commits the unit before it returns a successful response.
The tutorial scenario and its minimal resumable checkpoint remain in browser storage with a 30-day TTL. No tutorial telemetry table exists.

## Related Documents

- [System Architecture](SYSTEM_ARCHITECTURE.md)
- [Security and Tenant Isolation](../08_security_quality/SECURITY_AND_TENANT_ISOLATION.md)
- [Data and Seed](../07_data_and_seed/DATA_AND_SEED.md)
