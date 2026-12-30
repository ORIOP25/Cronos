# API Reference

## Purpose

This document lists the implemented HTTP routes, access requirements, and public provider contracts.

## Intended Reader

This document targets API consumers, frontend engineers, backend engineers, and QA engineers.

## Prerequisites

Read [Backend Architecture](BACKEND_ARCHITECTURE.md) and [Errors and Transactions](ERRORS_AND_TRANSACTIONS.md).

## What the System Does

FastAPI mounts application routes under `/api/v1`.
Protected routes resolve an active organization membership.
The liveness and readiness routes remain outside that prefix.

## Why the Behavior Exists

Stable route families keep frontend features and provider webhooks independent from implementation modules.

## Components and Ownership

| Area | Source |
| :--- | :--- |
| Router assembly | `backend/app/api/api.py` |
| Endpoint modules | `backend/app/api/v1/endpoints/` |
| Pydantic contracts | `backend/app/schemas.py` |
| Authentication dependencies | `backend/app/api/deps.py` |

## Data or Request Flow

1. Send JSON to an `/api/v1` route.
2. Include a Clerk Bearer token for protected routes.
3. Include an active organization in the Clerk session.
4. Provide route-specific IDs and payloads.
5. Read the JSON response or standard error detail.

## Endpoint Inventory

`Public` routes do not require a membership.
`Signed in` routes require a Clerk session and an active organization membership.
`Active` routes also require accepted legal documents and a `COMPLETED` Foundation.
`Admin` routes require the `admin` capability.
`Teacher` routes also require a linked teacher profile.
`Foundation admin` routes require the `admin` capability but not a completed Foundation.

### Public, health, session, Foundation, and legal

| Method | Route | Access |
| :--- | :--- | :--- |
| `GET` | `/health/live` | Public |
| `GET` | `/health/ready` | Public; returns `503` when dependencies fail |
| `GET` | `/api/v1/health` | Public; rate-limit exempt |
| `POST` | `/api/v1/contact` | Public; Turnstile; body limit 16 KiB |
| `POST` | `/api/v1/client-errors` | Public; body limit 4 KiB |
| `GET` | `/api/v1/public/timetables/{token}` | Public; secret link of one school |
| `GET` | `/api/v1/public/timetables/{token}/week` | Public; secret link of one school |
| `GET` | `/api/v1/public/free-rooms/{token}?day=YYYY-MM-DD` | Public; secret link of one school |
| `POST` | `/api/v1/session/bootstrap` | Signed in |
| `GET` | `/api/v1/foundation/status` | Signed in |
| `GET` | `/api/v1/foundation/draft` | Foundation admin |
| `PUT` | `/api/v1/foundation/draft` | Foundation admin |
| `POST` | `/api/v1/foundation/complete` | Foundation admin |
| `GET` | `/api/v1/legal/status` | Signed in |
| `POST` | `/api/v1/legal/acceptance` | Legal admin |

### Dashboard, analytics, and catalog

| Method | Route | Access |
| :--- | :--- | :--- |
| `GET` | `/api/v1/dashboard` | Admin |
| `GET` | `/api/v1/dashboard/insights` | Admin |
| `GET` | `/api/v1/analytics/availability-heatmap` | Active |
| `GET` | `/api/v1/courses/` | Active |
| `POST` | `/api/v1/courses/` | Admin |
| `GET` | `/api/v1/courses/{course_id}` | Active |
| `PATCH` | `/api/v1/courses/{course_id}` | Admin |
| `DELETE` | `/api/v1/courses/{course_id}` | Admin |
| `GET` | `/api/v1/courses/{course_id}/classes` | Active |
| `POST` | `/api/v1/courses/{course_id}/classes` | Admin |
| `PATCH` | `/api/v1/courses/{course_id}/classes/{class_id}` | Admin |
| `DELETE` | `/api/v1/courses/{course_id}/classes/{class_id}` | Admin |
| `GET` | `/api/v1/classes/` | Admin |
| `GET` | `/api/v1/classes/{class_id}` | Admin |
| `PATCH` | `/api/v1/classes/{class_id}/progress` | Admin |
| `GET` | `/api/v1/classes/{class_id}/subjects` | Active |
| `POST` | `/api/v1/classes/{class_id}/subjects` | Admin |
| `PATCH` | `/api/v1/classes/{class_id}/subjects/{subject_id}` | Admin |
| `DELETE` | `/api/v1/classes/{class_id}/subjects/{subject_id}` | Admin |
| `GET` | `/api/v1/classes/{class_id}/available-subjects` | Active |
| `GET` | `/api/v1/classes/subjects/{subject_id}/eligible-teachers` | Active |
| `GET` | `/api/v1/classes/{class_id}/availability` | Admin |
| `PUT` | `/api/v1/classes/{class_id}/availability` | Admin |
| `POST` | `/api/v1/classes/{class_id}/availability/copy` | Admin |
| `GET` / `POST` | `/api/v1/subjects/` | Active / Admin |
| `PATCH` / `DELETE` | `/api/v1/subjects/{subject_id}` | Admin |
| `PATCH` | `/api/v1/subjects/block-settings` | Admin |
| `GET` | `/api/v1/subjects/{subject_id}/joint-candidates` | Admin |
| `POST` | `/api/v1/joint-lesson-groups` | Admin; returns `201` |
| `PUT` / `DELETE` | `/api/v1/joint-lesson-groups/{group_id}` | Admin |
| `GET` / `POST` | `/api/v1/rooms/` | Active / Admin |
| `PATCH` / `DELETE` | `/api/v1/rooms/{room_id}` | Admin |
| `GET` / `POST` | `/api/v1/room-types/` | Admin; `POST` returns `201` |
| `PATCH` / `DELETE` | `/api/v1/room-types/{room_type_id}` | Admin |
| `GET` | `/api/v1/timeslots/` | Active |
| `GET` | `/api/v1/timeslots/range` | Active; `class_id` gives each day the grid of the building where the class is |

Each subject in `GET /api/v1/classes/{class_id}/subjects` carries `modules`, ordered by `order`, with `selected` per module. `POST` selects every module of the subject (D03). `PATCH /api/v1/classes/{class_id}/subjects/{subject_id}` accepts `module_ids`: an empty list is valid, repeated IDs or a module of another subject return `400 bad_request`, and a module of another organization returns `404 resource_not_found`. The write stores the selection on `class_subject_module` and records a scheduler change. `GET /api/v1/classes/{class_id}` and `PATCH /api/v1/classes/{class_id}/progress` count only the selected modules.

A joint lesson group joins two or more classes of one subject for a set of modules. `POST /api/v1/joint-lesson-groups` creates it, `PUT` replaces its classes, modules and teacher, and `DELETE` undoes it. `GET /api/v1/subjects/{subject_id}/joint-candidates?class_id={id}` lists the classes that can join the given class; the optional `group_id` includes the current members of that group (and the source class) so the editor can show the current selection and started modules, while the default excludes the source class and every joined class. In create mode, `include_source=true` adds the source class to the result so its selected, started and teacher facts are available; the default still excludes it. A source class without a current link in the organization returns `404`. Configuration rules return `400` with a `JOINT_*` code, except `JOINT_MODULE_STARTED` and `JOINT_CLASS_STARTED`, which return `409`. A group, teacher or module of another organization returns `404 resource_not_found`. `teacher_id` is required and positive; repeated `class_ids` or `module_ids` return `400`. Each subject in `GET /api/v1/classes/{class_id}/subjects` carries `joint_group` (or `null`). Changing the teacher of a member link changes every member link in one transaction. Removing a joint module from the checklist returns `409 JOINT_MODULE_LOCKED`, and removing a member link, archiving a member class, removing a joint module or deleting a subject in a joint group returns `409 resource_in_use`.

A subject takes `is_technological`, `block_min`, `block_max`, `block_day_max` (consecutive lesson periods, 1 to 12, `null` means no rule), `block_single_shift`, `is_concentrated` and `requires_computers`. Out of range returns `422 SUBJECT_BLOCK_RANGE`; a minimum above a maximum returns `422 SUBJECT_BLOCK_ORDER`, also when the stored values cause it. `PATCH /api/v1/subjects/block-settings` takes `subject_ids` and only the fields to change, and changes all the subjects or none (an unknown, archived or foreign id returns `404`). A room takes `computers` (default 0) and `course_ids`, the courses it prefers (empty means no preference; an unknown course returns `404`). The [Scheduler Engine](../03_scheduler_engine/README.md#key-behaviors) reads these fields for block rules, concentration order and room choice.

Classes, rooms and subjects accept and return an optional `external_code` (the eSchooling code, at most 50 characters). `PATCH /api/v1/classes/{class_id}/subjects/{subject_id}` accepts it too, as the code of that class subject, and each subject in `GET /api/v1/classes/{class_id}/subjects` carries `external_code` (own, or `null`) and `subject_external_code` (inherited). Blank text is stored as `null`. A class or room code that another non-archived class or room of the school already uses returns `409 external_code_in_use` with `context.resource` (`class` or `room`). Subject and class subject codes may repeat. Editing only a code is not a planning change.

Every `/api/v1/room-types` route, including the list, is administrator-only. The list returns the active types of the caller's school, with `room_count` and `subject_count` of the active rooms and subjects that use each type. `POST` creates a type with a name of 1 to 60 characters, `PATCH` renames it, and `DELETE` removes it. A name already used by another type of the same school returns `409 room_type_name_taken` (compared ignoring case and accents); a blank or over-long name returns `422`. Renaming or removing the fixed Normal type returns `409 room_type_fixed`. Removing a type used by an active room or subject returns `409 resource_in_use` with the names in `context.rooms` and `context.subjects`; a type kept only by archived objects is archived, and creating the same name again restores it with the same `id` and name. A type of another school returns `404 resource_not_found`. A non-administrator returns `403`.

A class takes an optional home room as `home_room_id` in `PATCH /api/v1/courses/{course_id}/classes/{class_id}`. The value is an active room of the same school; a room type id, a room of another school or an archived room returns `404 resource_not_found` and changes nothing. `null` makes the class Automática, and an absent field keeps the current room. A room with fewer seats than the class size returns `422` with code `home_room_capacity` and `context` `room_name`, `room_capacity` and `class_size`. Growing the class above its room later is accepted. Every change records a `CLASS_DEMAND` scheduler change. `ClassRead` returns `home_room_id`, and `GET /api/v1/classes/{class_id}` returns `home_room` (`id`, `name`, `capacity`, `room_type`) or `null`. `GET /api/v1/rooms/` returns `home_classes` (`id`, `name`) with the active classes that have the room as home room. Archiving or deleting a room sets those classes back to Automática in the same transaction, and each one records a `CLASS_DEMAND` change.

A room or a subject takes the school type it needs as `room_type_id`. `POST /api/v1/rooms/` and `POST /api/v1/subjects/` without the field, or with `null`, use the school's Normal type; `PATCH` without the field keeps the current type, and an explicit `null` goes back to Normal. The write bodies reject unknown fields with `422`, so the removed `type` (rooms) and `required_room_type` (subjects) keys never save a Normal room or subject silently. Every room and subject read returns the nested `room_type` (`id`, `name`, `is_normal`), including `GET /api/v1/courses/{course_id}`, `GET /api/v1/classes/{class_id}`, the subject list of `GET /api/v1/classes/{class_id}/subjects` and the teacher progress reads. An identifier that does not exist, belongs to another school or is archived returns `404 resource_not_found` and changes nothing.

### Members and teachers

| Method | Route | Access |
| :--- | :--- | :--- |
| `GET` | `/api/v1/members/` and `/api/v1/members` | Admin |
| `GET` | `/api/v1/members/me` | Signed in |
| `POST` | `/api/v1/members/` and `/api/v1/members` | Admin; returns `201` |
| `GET` | `/api/v1/members/{member_id}` | Admin |
| `PATCH` | `/api/v1/members/{member_id}` | Admin |
| `POST` | `/api/v1/members/{member_id}/remove` | Admin |
| `POST` | `/api/v1/members/{member_id}/resend-invitation` | Admin |
| `POST` | `/api/v1/members/{member_id}/retry-sync` | Admin |
| `POST` | `/api/v1/members/{member_id}/restore` | Admin |
| `GET` | `/api/v1/teachers/` | Admin |
| `GET` | `/api/v1/teachers/me/availability` | Teacher |
| `PUT` | `/api/v1/teachers/me/availability` | Teacher; rate limit `30/minute` |
| `GET` | `/api/v1/teachers/{teacher_id}/availability` | Active; self or admin |
| `PUT` | `/api/v1/teachers/{teacher_id}/availability` | Admin |
| `GET` | `/api/v1/teachers/me/presence` | Teacher |
| `GET` | `/api/v1/teachers/{teacher_id}/presence` | Active; self or admin |
| `PUT` | `/api/v1/teachers/{teacher_id}/presence` | Admin |
| `GET` | `/api/v1/teachers/me/progress` | Teacher |

### Administrative CSV import

| Method | Route | Access |
| :--- | :--- | :--- |
| `GET` | `/api/v1/imports/templates?resource=…` | Admin; ZIP with one model per repeated `resource` |
| `GET` | `/api/v1/imports/templates/{resource}` | Admin |
| `POST` | `/api/v1/imports/validate` | Admin; body limit 8 MiB |
| `POST` | `/api/v1/imports/commit` | Admin; body limit 8 MiB; returns `201` |
| `POST` | `/api/v1/imports/workbook/validate` | Admin; school plan `.xlsx` in base64; body limit 8 MiB; `200` with `can_commit` and `kind` (`school_plan`, `availability_proposals` when the workbook has the PROPOSTAS sheet and is not the school plan, or null when not recognised); writes nothing |
| `POST` | `/api/v1/imports/workbook/commit` | Admin; same body as validate; revalidates under the school-year locks and writes all or nothing; `201` with `import_id`, `change_counts`, `warnings`; `422` `bulk_import_validation_failed` with the preview in `detail.context` when it cannot commit |
| `POST` | `/api/v1/imports/availability-proposals/validate` | Admin; proposals `.xlsx` in base64 plus `answers`; `200` preview with `can_commit`, `counts`, `questions` and `issues`; writes nothing |
| `POST` | `/api/v1/imports/availability-proposals/commit` | Admin; same body as validate; revalidates under the school-year locks and replaces the chosen teachers' availability in the grids visible today in every building (marks, lunch, alternation and every week 2 mark; week 1 marks of other grid versions stay) or writes nothing; `201` with `import_id`, `changed_teachers`, `counts`, `warnings`; `422` `bulk_import_validation_failed` with the preview in `detail.context` when it cannot commit |

See [Bulk Import CSV](../07_data_and_seed/BULK_IMPORT_CSV.md) for the exact templates, limits, issues and atomicity rules.
See [Teacher availability import](../02_domain_model/TEACHER_AVAILABILITY_IMPORT_TECH_SPEC.md#propostas-de-disponibilidade-s18) for the PROPOSTAS workbook format and rules.
The `class_availability`, `teacher_availability` and `teacher_presence` resources accept `files.class_availability`, `files.teacher_availability` and `files.teacher_presence`.

### School configuration

| Method | Route | Access |
| :--- | :--- | :--- |
| `GET` / `POST` | `/api/v1/school/settings/` | Admin |
| `GET` / `PUT` | `/api/v1/school/settings/schedule-priorities` | Admin |
| `GET` / `PUT` | `/api/v1/school/settings/public-timetable` | Admin |
| `POST` | `/api/v1/school/settings/public-timetable/regenerate` | Admin |
| `GET` / `PUT` | `/api/v1/school/settings/free-rooms` | Admin |
| `POST` | `/api/v1/school/settings/free-rooms/regenerate` | Admin |
| `POST` | `/api/v1/school/settings/soft-reset` | Admin |
| `GET` / `POST` | `/api/v1/school/grid-settings/` | Admin |
| `POST` | `/api/v1/school/grid-settings/regenerate` | Admin |
| `GET` | `/api/v1/school/grid-configuration/` | Admin |
| `POST` | `/api/v1/school/grid-changes/preview` | Admin |
| `POST` | `/api/v1/school/grid-changes` | Admin |
| `GET` | `/api/v1/school/grid-changes/pending` | Admin |
| `GET` | `/api/v1/school/calendar-events/` | Active |
| `POST` | `/api/v1/school/calendar-events/preview` | Admin |
| `POST` | `/api/v1/school/calendar-events/` | Admin |
| `PUT` | `/api/v1/school/calendar-events/{event_id}` | Admin |
| `DELETE` | `/api/v1/school/calendar-events/{event_id}` | Admin |

`POST /api/v1/school/settings/` also saves the lesson switches. Turning `lesson_logs_enabled` off while past published lessons or substitutions would count returns `409 lesson_credit_confirmation_required` with `context.lessons` and `context.minutes`; repeating the request with `confirm_lesson_credit: true` saves the switch and counts them automatically. Turning approval on without lesson logs returns `422 lesson_approval_requires_logs`, and turning logs off with pending approvals returns `409 lesson_approvals_pending`.
School settings validate the combined stored and submitted dates.
When the calendar and `preferred_end_date` change together, the scheduler year persists all three dates before recording the calendar change.
Invalid date combinations return `422`.
Schedule-priority settings return the 11 levels the school chooses and their recommended defaults. `finish_early` is fixed at the maximum and is not part of the contract. The update requires exactly those 11 criteria with integer levels from 0 to 4; a request with `finish_early` or a missing criterion returns `422 schedule_priorities_invalid`. A changed value invalidates a pending proposal. Saving the same resolved levels leaves the scheduler revision unchanged.
Each `affected_availabilities` entry of `POST /school/grid-changes/preview` includes a `classes` list.
The public timetable settings return `{enabled, token}`. Turning the link on the first time creates a 22-character token; turning it off keeps it, and `regenerate` replaces it. These writes are not scheduler state.
The public routes resolve the token with `app_security.resolve_public_timetable_organization`, then read under that school's tenant context. An unknown, disabled or replaced token, or a deactivated school, returns `404 public_timetable_unavailable`; a class of another school or an archived class returns `404 public_class_not_found`. The week lists only the approved version, and each item carries only the date, day of week, times, subject (id and name), room and `status` (`SCHEDULED` or `CANCELLED`); a group lesson also sets `group_lesson` true. See the [Tech Spec — Horário público das turmas](../02_domain_model/PUBLIC_CLASS_TIMETABLE_TECH_SPEC.md).

The free rooms settings have the same `{enabled, token}` shape and the same off/regenerate rules, with their own token. `GET /api/v1/public/free-rooms/{token}?day=YYYY-MM-DD` resolves the token with `app_security.resolve_free_rooms_organization` under the same security; an unknown, disabled or replaced token, or a deactivated school, returns `404 free_rooms_unavailable`. The optional `day` defaults to the school's today and must be today to 14 days ahead, otherwise `422 free_rooms_day_outside`. The answer is `{school_name, today, last_day, day, state, buildings}` with `state` `OPEN`, `NO_LESSONS`, or `NO_SCHEDULE`; when not `OPEN`, `buildings` is empty. Each building (only those with `has_own_grid`, in `sort_order`) carries rooms (not archived, natural name order) with `capacity`, `computers`, and `free` intervals (`HH:MM`). Busy hours come from the active version lessons (except withdrawn logs, `GAP` decisions, and substituted lessons replaced by an active block), active V1 operational blocks, published group lessons, and rules that close the room. The answer carries no internal identifier and no teacher, class, subject, or group name.

### Buildings, room types and roles

| Method | Route | Access |
| :--- | :--- | :--- |
| `GET` | `/api/v1/buildings/` | Active |
| `POST` / `PATCH` / `PUT` / `DELETE` | `/api/v1/buildings/`, `/api/v1/buildings/{building_id}` | Admin; `409` for a building in use or the only one |
| `GET` | `/api/v1/classes/{class_id}/building-days/` | Active |
| `POST` / `PATCH` / `PUT` / `DELETE` | `/api/v1/classes/{class_id}/building-days/`, `…/{day_id}` | Admin |
| `POST` | `/api/v1/room-types/{room_type_id}/merge` | Admin; `target_id` receives the rooms and subjects |
| `GET` / `POST` / `PATCH` / `DELETE` | `/api/v1/role-types`, `/api/v1/role-types/{role_type_id}` | Admin |
| `GET` / `PUT` | `/api/v1/role-settings` | Admin |
| `GET` | `/api/v1/teachers/{teacher_id}/roles` and `…/roles/week?week_start=` | Active; self or admin |
| `POST` / `PATCH` / `DELETE` | `/api/v1/teachers/{teacher_id}/roles`, `…/roles/{role_id}` | Admin |
| `GET` / `POST` / `PATCH` / `DELETE` | `/api/v1/meetings`, `/api/v1/meetings/{meeting_id}` | Admin |
| `POST` | `/api/v1/meetings/preview` | Admin; lists the affected lessons and returns `confirmation_fingerprint` |

The grid settings, grid change, timeslot and availability routes take an optional `building_id`; without it they use the first building.
The class update takes `building_id` and `director_teacher_id`; the course update takes `director_teacher_id`.
Creating or changing a meeting that withdraws published lessons needs the `confirmation_fingerprint` of the preview, otherwise it returns `409`; a changed set of lessons also returns `409`.
The week of roles is calculated on reading: protected blocks, meetings, then the hours of the other roles in free blocks.

### Class hours

| Method | Route | Access |
| :--- | :--- | :--- |
| `GET` / `PUT` | `/api/v1/school/settings/class-hours` | Admin; `PUT` replaces the limits, the short day and the lunch turns |

A building takes at most two lunch turns that do not overlap; turns that touch are valid. Invalid values return `422`, and a building of another school returns `404`.

### School rules

| Method | Route | Access |
| :--- | :--- | :--- |
| `GET` / `POST` | `/api/v1/school-rules` | Admin; the list includes ended and switched off rules; `POST` returns `201` |
| `PUT` / `DELETE` | `/api/v1/school-rules/{rule_id}` | Admin; `PUT` replaces the whole rule |
| `PATCH` | `/api/v1/school-rules/{rule_id}/status` | Admin; `ACTIVE`, `OFF` or `TO_CONFIRM` |
| `POST` | `/api/v1/school-rules/preview` | Admin; writes nothing; optional `rule_id` of the rule being edited |

The accepted kinds are the keys of `TRANSLATORS` in [rule_translation.py](../../backend/app/scheduler/infrastructure/rule_translation.py); an invalid rule returns `422` with a `SCHOOL_RULE_*` code. A `FIXED_LESSON` rule also needs an assignment of that teacher and class (`SCHOOL_RULE_ASSIGNMENT_REQUIRED`) and a grid slot inside its hours on one of the weekdays or dates of the rule (`SCHOOL_RULE_NO_SLOT`). It accepts one optional `building` target, the place where the lessons happen: the place needs a room (`SCHOOL_RULE_PLACE_WITHOUT_ROOM`), and a place with its own grid gives the slots. A rule with a place takes all its hours, so `params.lessons` is refused (`SCHOOL_RULE_PARAM_INVALID`). Switching a rule on runs the same checks.
A target of another school, or a new target that is archived or inactive, returns `404`.
A rule that lost a target reads as `TO_CONFIRM` and cannot be switched on until it is saved again (`422` `SCHOOL_RULE_TARGETS_MISSING`); switching it off always works.
Each rule carries one Portuguese `sentence`; the preview adds `affected_lessons` (future published lessons against the rule), `conflicts`, and for a proportional teacher-hours rule `weeks` with the shorter weeks and their values.
Saving a rule changes no lesson. `rule_conflicts` in [school_rules.py](../../backend/app/scheduler/domain/school_rules.py) finds the pairs that cannot both be met, for the preview and the preflight. A `SUBJECT_WINDOW` of a building reaches a `FIXED_LESSON` as in the translation: by the building of the class that day. The preflight reports `RULE_CONFLICT` and `RULE_TO_CONFIRM` as warnings, and `ROOM_RULE` when the room rules leave an assignment without a room.
`affected_lessons` counts a joint lesson once. It does not include the lessons that the teacher gives as a substitute.
The progression report uses one weekly grid per school, as before: rules limited to another building follow that grid's hours.

### Student groups

The engine chooses the hours of the groups that need no confirmation (see [Scheduler Engine](../03_scheduler_engine/README.md#key-behaviors)). Each proposal stores them in `scheduler_group_lesson_v1`; they are never lessons of a module, so they have no credit, sumário, approval or debt.
`GET /schedule/week` returns them with `block_source` `group` and `student_group`, with no `subject` or `module`; `class_info` is `null` in the teacher and room views and `class_infos` lists the classes of the group.
The public week shows only the time, the room and `subject_name` `Aula de grupo`, with `subject_id` `null` and `group_lesson` `true`.
A substitution treats the teacher and the room of a group lesson as busy, and counts the lesson in the teacher's limits.

| Method | Route | Access |
| :--- | :--- | :--- |
| `GET` / `POST` | `/api/v1/student-groups` | Admin; `POST` returns `201` |
| `GET` / `PUT` / `DELETE` | `/api/v1/student-groups/{group_id}` | Admin; `PUT` replaces the whole group; `DELETE` returns `204` |

`StudentGroupWrite` in [schemas.py](../../backend/app/schemas.py) owns the fields and their limits; an invalid value returns `422`.
A teacher, room, subject or class of another school, or a new one that is archived or inactive, returns `404`.
A save returns `400` with `group_room_too_small`, `group_too_many_students` or `group_subject_missing`.
It returns `409` with `group_impossible` when the group needs one teacher in two places: two linked classes have the same teacher in the linked subject, or the group teacher teaches a linked class. The context lists each teacher and the classes.
Two classes in one joint lesson group of the subject count as one, whatever modules it covers.
A repeated name, without regard to case, returns `409` with `group_name_exists`.
`needs_confirmation` is true when a class of the group was deleted or a resource of it is archived; `confirmation_reasons` says which.
A group with stored group lessons cannot be deleted (`409` `resource_in_use`).

### Scheduler and schedule operations

| Method | Route | Access |
| :--- | :--- | :--- |
| `POST` | `/api/v1/scheduler/generate` | Admin; rate limit `5/minute` per school; returns `202` |
| `GET` | `/api/v1/scheduler/status` | Active |
| `GET` | `/api/v1/scheduler/jobs/{job_id}` | Active |
| `POST` | `/api/v1/scheduler/jobs/{job_id}/cancel` | Admin |
| `GET` | `/api/v1/scheduler/drafts/current` | Active |
| `GET` | `/api/v1/scheduler/drafts/{proposal_id}/diff` | Active |
| `POST` | `/api/v1/scheduler/drafts/{proposal_id}/approve` | Admin |
| `POST` | `/api/v1/scheduler/drafts/{proposal_id}/reject` | Admin |
| `GET` | `/api/v1/scheduler/deadline-authorizations` | Admin; active school year only |
| `POST` | `/api/v1/scheduler/deadline-authorizations` | Admin; idempotent grant for `class_ids` |
| `DELETE` | `/api/v1/scheduler/deadline-authorizations/{class_id}` | Admin; returns `204` |
| `GET` | `/api/v1/schedule/week` | Active; teacher scope is restricted; `room_id` and `proposal_id` admin only; rate limit `60/minute;600/hour` |
| `GET` | `/api/v1/schedule/me/horizon` | Teacher; rate limit `300/hour` |
| `PUT` | `/api/v1/schedule/operational-blocks/{id}/log` | Active; assigned teacher or admin |
| `PUT` | `/api/v1/schedule/lessons/{lesson_id}/log` | Active; assigned teacher or admin |

Scheduler status exposes `active_proposal_id` for the approved proposal linked to the active version, or `null` when absent.
A deadline authorization lets an active class finish after `preferred_end_date`, up to `school_hard_end_date`. Each item carries the class, the granting membership and name, and the instant. Grant skips classes that are already authorized and refuses an archived, unknown or foreign class with `404 resource_not_found`; revocation deletes the row, records who acted and when, and leaves past lessons unchanged.
`GET /scheduler/jobs/{job_id}` returns a `diagnostics` list with one proven entry per affected class. A proven joint isolation (`JOINT_NO_COMMON_TIME`) returns one entry per member class, each with the current class name and subject name, so the client can name every class and the subject. A class or subject deleted before the read keeps a null name and the client shows the generic message.
Weekly schedule reads return published lesson intervals, resource identifiers, module projections, and operational log state.
`GET /schedule/week?room_id=N` returns the week of one room for an admin: the room's lessons, the substitution blocks in that room and the room's group lessons, with a joint lesson as one block with all its classes. A lesson substituted in another room leaves the original room. `room_id` alone is a valid filter. A teacher without admin receives `403` with `teacher_schedule_forbidden`.
`GET /schedule/week?proposal_id=N` returns a read-only preview of pending proposal `N` in the same format.
Only an admin may pass `proposal_id`. A teacher who passes it receives `403` with `proposal_preview_forbidden`; an actor who is neither admin nor teacher receives `403` with `teacher_schedule_forbidden`, as without the parameter.
The proposal must be `PENDING` and belong to the active school year, or the route returns `404` with `proposal_not_found`.
Preview slots set `can_complete` and `can_create_occurrence` to `false` and `blocked_reason` to `proposal_preview`.
A preview omits operational substitution blocks and works before any version is active.
`GET /scheduler/drafts/{proposal_id}/diff` lists the changes of student group lessons in `groups`, and their number in `counts.group_changes`.
The optional `limit` (1 to 1000) caps `physical`, `groups` and `modular` per list while `total_changes` counts all physical and group rows and the other fields stay complete.
Each row has `change_type` (`ADDED`, `REMOVED`, `MOVED`, or `ROOM_CHANGED`), `group_id`, `group_name`, and `before` and `after` (`date`, `start`, `end`, `room_id`, or `null`).
Past and protected lessons are not listed. A change of teacher alone is not listed.
There is no separate proposal-lesson listing route.
The API has no observability summary routes, no `POST /api/v1/occurrences/` create route, and no `GET /api/v1/scheduler/drafts/{id}/lessons` route.

### Progression

| Method | Route | Access |
| :--- | :--- | :--- |
| `GET` | `/api/v1/progression` | Admin |

`GET /api/v1/progression` returns the read-only progression report of the active school year for one school.
Each class carries `deadline_authorized`; the authorized classes come from `/api/v1/scheduler/deadline-authorizations`.
Each class carries hours, school days left, weeks left, required weekly pace, and its risk status and causes, all defined in [`domain/progression.py`](../../backend/app/scheduler/domain/progression.py).
The free hours of a class never exceed the school's class hour limits. The weekly limit of the current week also counts the lessons already given in it.
`class_max_week_minutes` is the school's weekly limit or `null`; the class flag `above_35_hours` compares the pace with that limit, or with 35 hours without one. The teacher flag always uses 35 hours.
Subjects and modules carry their own hours and missing minutes.
Each active teacher appears once, with joint lessons counted once.
`is_estimate` is `true` when no active schedule version exists.
A school configuration error returns `422` with the snapshot error code.

### Publication by periods

| Method | Route | Access |
| :--- | :--- | :--- |
| `GET` | `/api/v1/scheduler/publication` | Admin |
| `POST` | `/api/v1/scheduler/publication` | Admin; optimistic concurrency via `expected_published_until` (`409 publication_conflict`) |
| `PUT` | `/api/v1/scheduler/publication/settings` | Admin; toggles `publish_by_periods_enabled` (default `false`) |

When **Publicar por períodos** is enabled, teacher schedules, roles, public links (`/horario/:token`, `/salas-livres/:token`), and grid changes (`grid_change_service.py`) respect `published_until`. Regeneration protects published dates together with the stability window; `GET /api/v1/scheduler/drafts/current` includes `published_changes` and `deferred_published_debt` directly on the pending proposal so the administrator sees them before approving.

### Exports and eSchooling

| Method | Route | Access |
| :--- | :--- | :--- |
| `GET` | `/api/v1/exports/context` | Admin; default dates, counts, revision number, `unpublished_warning`, and history |
| `GET` | `/api/v1/exports/history` | Admin; `limit` 1..500 (default 50) |
| `POST` | `/api/v1/exports/pdf` | Admin; `mode` `classes`, `teachers`, or `zip`; max 12 weeks (`83` days delta); `503 export_busy` if busy > 20 s, `422 export_no_lessons` if empty |
| `GET` / `PUT` | `/api/v1/exports/eschooling/settings` | Admin; toggles `eschooling_export_enabled` (default `false`) |
| `GET` | `/api/v1/exports/eschooling/verify` | Admin; returns `enabled: false` immediately when off; when on, returns rows, grouped missing codes (with `course_id` / `member_id` for inline editing via existing routes), `manual_items`, `last_passed`, and `changes` since the latest pass per day |
| `POST` | `/api/v1/exports/eschooling/mark-passed` | Admin; records a compact `ESCHOOLING` snapshot in `schedule_export` (`422 eschooling_missing_codes` if codes are missing, `422 export_no_lessons` if empty) |

`POST /api/v1/exports/pdf` returns `X-Export-Revision`, `X-Export-SHA256`, and `X-Export-Unpublished-Warning`, exposed via CORS. Saving a duplicate teacher `process_number` returns `409 process_number_in_use`.

### Occurrences, lesson approvals, and webhooks

| Method | Route | Access |
| :--- | :--- | :--- |
| `GET` | `/api/v1/occurrences/` | Admin |
| `GET` | `/api/v1/occurrences/{occurrence_id}` | Admin |
| `PATCH` | `/api/v1/occurrences/{occurrence_id}` | Admin |
| `POST` | `/api/v1/occurrences/{occurrence_id}/cancel` | Admin |
| `GET` | `/api/v1/occurrences/debts` | Admin |
| `POST` | `/api/v1/occurrences/absence-period/preview` | Admin |
| `POST` | `/api/v1/occurrences/absence-period` | Admin |
| `GET` | `/api/v1/occurrences/{occurrence_id}/substitutes/recommendations` | Admin |
| `GET` | `/api/v1/occurrences/{occurrence_id}/substitutes/diagnostics` | Admin |
| `GET` | `/api/v1/lesson-edits` | Admin; last 50 edits by hand of the published timetable |
| `GET` | `/api/v1/lesson-edits/places?lesson_id=&week_start=` | Admin; each time of the week, possible or with `reasons` |
| `GET` | `/api/v1/lesson-edits/offers?class_id=&date=&start_time=&end_time=` | Admin; subjects with hours left for an empty hour |
| `POST` | `/api/v1/lesson-edits/move` | Admin; carries the hour and room that the screen showed |
| `POST` | `/api/v1/lesson-edits/create` | Admin; returns `201` |
| `POST` | `/api/v1/lesson-edits/remove` | Admin; carries the hour and room that the screen showed |
| `POST` | `/api/v1/lesson-edits/{edit_id}/undo` | Admin; only the last edit of a lesson of the active timetable |
| `GET` | `/api/v1/lesson-approvals/` | Admin |
| `POST` | `/api/v1/lesson-approvals/decisions` | Admin |
| `POST` | `/api/v1/webhooks/clerk` | Public; Svix signature required; body limit 256 KiB |

## Onboarding API Contract

All paths below are relative to `/api/v1`.

| Method | Path | Actor | Purpose |
| :--- | :--- | :--- | :--- |
| `POST` | `/session/bootstrap` | Authenticated Clerk organization administrator | Reconcile the provider organization and current member. |
| `GET` | `/foundation/status` | Signed-in organization member | Read Foundation status and completion timestamps. |
| `GET` | `/foundation/draft` | Foundation administrator | Read the current draft, version, step, and data. |
| `PUT` | `/foundation/draft` | Foundation administrator | Validate and save a draft with `expected_version`. |
| `POST` | `/foundation/complete` | Foundation administrator | Validate, persist, and complete the Foundation. |
| `GET` | `/legal/status` | Signed-in organization member | Read the current Terms, DPA, and Privacy acceptance status. |
| `POST` | `/legal/acceptance` | Organization administrator | Record the current combined legal acceptance idempotently. |
| `GET` | `/readiness/bases` | Active administrator | Read cumulative readiness depth and issues. |
| `GET` | `/readiness/prevalidation` | Active administrator | Check blockers and warnings before generation. |
| `GET` | `/dashboard` | Active administrator | Read `PREPARATION` or `OPERATIONAL` dashboard data. |
| `GET` | `/dashboard/insights` | Active administrator | Read weekly trends, the debt line, and rankings. See [Operational Dashboard](../04_operational_features/OPERATIONAL_DASHBOARD.md). |

`GET /readiness/prevalidation` accepts the optional `strategy` query parameter from
[`ScheduleGenerationStrategy`](../../backend/app/models.py). It defaults to
`COMPLETE_GENERATION`; timetable updates request `ADAPTIVE_REPAIR` so the report
matches the operation that will run.
For adaptive repair, presence blockers use the snapshot's residual demand.
Teachers with only protected or completed lessons retain their presence exemption.

`GET /readiness/bases` returns exactly six cumulative public step codes, in this
order: `ACTIVE_CLASSES`, `MODULES`, `TEACHERS`, `TEACHER_ASSIGNMENT`,
`COMPATIBLE_ROOM`, and `TEACHER_AVAILABILITY`. `CLASS_SUBJECTS` and `TIMESLOTS`
are not public readiness steps. Foundation owns the weekly grid and final
prevalidation continues to report `MISSING_TIMESLOTS` when it is absent.
Prevalidation reports `CLASS_SUBJECT_WITHOUT_MODULES` when an active class subject has no selected module.

`GET /readiness/prevalidation` adds the `CLASS_WITHOUT_AVAILABILITY` blocker
when an eligible class saved an availability grid with no marked block.

For `NO_ELIGIBLE_ROOM` blockers, the issue context exposes
  `required_room_type_name` as the school’s room-type label. Compatibility is
  checked against the room-type catalogue ID, so custom room types remain distinct
  even when their labels are similar.

`PUT /foundation/draft` accepts `expected_version`, `current_step` from 1 to 10, and a strict Foundation data object.
The response returns the new version.
`POST /foundation/complete` accepts the expected version and `confirmed: true`.
It returns `COMPLETED`, the completion timestamp, and the generated timeslot count.

`POST /legal/acceptance` accepts only the following command:

```json
{
  "acceptance_confirmed": true,
  "terms_version": "2026-01",
  "dpa_version": "2026-01",
  "privacy_version": "2026-01"
}
```

The response contains the evidence ID, organization ID, accepting membership snapshot,
authority confirmation, three document versions, and the server timestamp.
Historical legal identity fields remain nullable and are never required for new records.

The database dependency uses function scope for endpoint transactions.
The dependency commits after the handler returns and rolls back on error.
Therefore a successful write response confirms a committed state.

Important error codes are `FOUNDATION_DRAFT_VERSION_CONFLICT`, `FOUNDATION_INCOMPLETE`, `FOUNDATION_ALREADY_COMPLETED`, `ACTIVE_SCHOOL_YEAR_REQUIRED`, and `PREFLIGHT_STALE`.

## Contracts and Invariants

- Protected routes derive `organization_id` from the active membership.
- The API does not accept a client-supplied tenant ID as authority.
- `GET /api/v1/progression` is read-only and reports only the active school year of the caller's organization.
  A snapshot configuration error returns `422` with its original code.
- The contact route returns `204` on accepted or honeypot submissions.
- Production hides FastAPI documentation routes through settings.

### Occurrence payload compatibility

The public occurrence update and cancel payloads no longer accept the
free-text `reason` field. Clients that still send it receive `422`; this is an
intentional incompatible contract change. Consumers must remove the field
before rollout.

### Occurrence decisions and lesson execution

A pending occurrence creates no debt and no execution. The decision stores the
decision, instant, author, and reversal reason on the v1 lesson log. Clients
must not infer the decision from a debt balance.

- `GIVEN` requires the lesson end instant. Before it the API returns `422` with
  code `lesson_not_finished` and persists no effect.
- `GAP` creates the debt claim once for the original subject.
- `SUBSTITUTED` creates the same debt claim and a planned operational block.
  Planning credits no execution and reports `hours_given` as zero.
- Completing the operational block credits only the substitute subject.
- Reversing a completed substitute block requires
  `cancel_completed_substitute_log=true`; otherwise the API returns `409`.

The occurrence read exposes `substitute_block_id`,
`substitute_execution_status`, `ends_at`, `can_complete`, and
`blocked_reason`. The weekly read returns operational substitution slots with
`block_source="operational"` and hides the original lesson.

`GET /api/v1/occurrences/{id}/substitutes/diagnostics` returns every candidate
with `eligible`, structured `exclusions`, and `setup_actions`.
`PUT /api/v1/teachers/{teacher_id}/availability` lets an administrator update a
teacher availability grid without sending an invite.
The administrative availability reads and writes accept optional `on_date`.

Availability stores school marks only: Aulas (2), Adicionais (0) and, for teachers, Cargos (3).
A blank timeslot has no row; a teacher or class that never saved is not submitted and is free everywhere.
Teacher `GET` returns `{submitted, alternation_start, slots: [{timeslot_id, week, score}], lunch: [{weekday, week, start_time}], lunch_window_start, lunch_window_end, lunch_min_duration_minutes}`
with stored rows only; the last three fields mirror the school lunch rule (`OrganizationGridSettings`) for read-only display, including for the teacher's own `/me/availability` read, and are `null` when the rule is not configured. Teacher `PUT` takes the same body without `submitted`, replaces the whole grid in one transaction and sets `submitted`.
Week 2 and week 2 lunch rows need `alternation_start`. Class `GET` returns `{submitted, slots: [{timeslot_id, score}]}` (scores 0 or 2);
class `PUT` takes `{slots}` and sets `submitted`; copy also copies `submitted`.
Scores 1 and -1 and Cargos on a class answer 422.
Both requests select the grid valid on that school date.
Saving replaces that grid's preferences and preserves other grid versions.
The route uses `teacher_id`, not the organization membership identifier.

### Teacher presence

`GET /api/v1/teachers/{teacher_id}/presence` and
`PUT /api/v1/teachers/{teacher_id}/presence` read and write one teacher's optional
presence rule.
`PUT` requires the `admin` capability; `GET` allows the administrator or the
teacher themselves, and returns `403` for another teacher.
`GET /api/v1/teachers/me/presence` returns the rule of the teacher linked to the
caller, and `403` when the caller has no teacher profile.
Every route uses `teacher_id`, never the organization membership identifier, and
filters by `organization_id`; another organization's teacher returns
`404 resource_not_found`.

The rule is stored on `teacher` and survives grid versions and school years.
`TeacherPresence` carries `lunch_required`, `minimum_hours` and `max_gap_hours`.
`minimum_hours` and `max_gap_hours` are either both `null` or both set;
`minimum_hours` is between 1 and 12, `max_gap_hours` between 0 and 12.
Out-of-range values and an unpaired range return `422`.
Writing an unchanged rule records no scheduler change event.
A real change records `record_scheduler_change` with `entity_type="TEACHER_PRESENCE"`
and `active_resource` equal to whether the teacher has an assignment, so the
readiness fingerprint and the input revision follow the rule (D15).
`MemberRead.teacher_presence` exposes the same object for the Equipa list, or
`null` for a member without a teacher profile.

The normal summary route cannot change
the state of a lesson with an active occurrence decision.

The `schedule_health` widget exposes `annual_class_average`,
`annual_teacher_average`, `classes_total`, `teachers_total`, `period_start`, and
`period_end`. The annual denominator is the population present in the approved
schedule version. The weekly indicators use a closed Monday-to-Sunday window.
`classes_archived` counts archived classes still present in that approved version.
Archiving a catalog class does not remove its approved lessons or change the annual denominator.

### Class module selection

A class-subject link selects the modules the class takes for its grade level.

`GET /api/v1/classes/{class_id}/subjects` returns `modules`, sorted by `order`, each with a `selected` flag.
`POST /api/v1/classes/{class_id}/subjects` selects every module of the subject.
`PATCH /api/v1/classes/{class_id}/subjects/{subject_id}` accepts an optional `module_ids` list.
An empty list clears the selection.
An omitted or `null` `module_ids` leaves the selection unchanged.
`modules` is an optional list of `{module_id, teacher_id, required_minutes, order}` for modules that are selected in the class.
A field that is left out stays as it is; a field sent as `null` inherits the subject teacher, the catalogue hours or the catalogue order.
The route returns `400` with `teacher_inactive`, `teacher_competency_missing`, `module_hours_below_given` (the context has `given_minutes` and `required_minutes`), `module_hours_below_debt` (the hours given plus the open debt of the module are more than the new hours; the context adds `debt_minutes`) or `module_order_invalid`, and `409` with `joint_module_values_differ` (also when the own order puts the joint modules of the class in another relative order than in the other classes of the group; the joint group routes check the same).
With a school year, the route projects the class and the subject in the same transaction.

Each module of `GET /api/v1/classes/{class_id}/subjects` also carries the values the class uses: `teacher_id`, `teacher_name` and `teacher_is_active` (the own teacher, else the subject teacher), and `hours_total` and `order` (own, else catalogue).
`own_teacher_id`, `own_required_minutes` and `own_order` are `null` when the module inherits, and `catalogue_hours_total` and `catalogue_order` give the inherited values.
`teacher_is_active` is `false` for an archived teacher and `null` when the module has no teacher.
The read uses the class module rules in `backend/app/scheduler/infrastructure/class_modules.py` (`effective_module`) and one extra query for all teachers, so the number of queries does not grow with the modules.
Each module of `GET /api/v1/classes/{class_id}` carries the same effective `teacher_id`, `teacher_name` and `teacher_is_active`.
Each candidate of `GET /api/v1/subjects/{subject_id}/joint-candidates` lists `modules` with `module_id`, the effective `teacher_id`, `own_teacher_id` and the effective `required_minutes`.

The `PATCH` route validates the whole list before it writes.
Duplicate IDs and modules from another subject return `400`.
A module from another organization returns `404`.
An archived class returns the current archived-class error.

`GET /api/v1/classes/{class_id}` and the progress reads count only the selected modules.
`PATCH /api/v1/classes/{class_id}/progress` rejects an unselected module with the existing `400` curriculum error, on both the v1 and the legacy path.
Prevalidation and a generation or grid-change request return `CLASS_SUBJECT_WITHOUT_MODULES` when an active link has no selected module.

### Rate limits

SlowAPI enforces a default of `200 per day` and `50 per hour` per client.
The fail-closed middleware returns `503 RATE_LIMIT_UNAVAILABLE` when Redis
storage fails. Endpoint-specific limits are:

| Route | Limit |
| :--- | :--- |
| `POST /api/v1/contact` | `20/day` and `5/hour` |
| `POST /api/v1/client-errors` | `5/minute` |
| `PUT /api/v1/teachers/me/availability` | `30/minute` |
| `POST /api/v1/scheduler/generate` | `5/minute` per school, from any address |
| `GET /api/v1/schedule/week` | `60/minute` and `600/hour` |
| `GET /api/v1/schedule/me/horizon` | `300/hour` |
| `GET /api/v1/public/timetables/{token}` and `.../week` | `300/minute` (a school can share one IP) |
| `GET /api/v1/public/free-rooms/{token}` | `300/minute` (a school can share one IP) |

`GET /api/v1/health` is rate-limit exempt.

### Request body limits

`RequestBodyLimitMiddleware` bounds the body before parsing. The default limit is
`1 MiB`. Route overrides are:

| Route | Limit |
| :--- | :--- |
| `POST /api/v1/contact` | `16 KiB` |
| `POST /api/v1/webhooks/clerk` | `256 KiB` |
| `POST /api/v1/client-errors` | `4 KiB` |
| `POST /api/v1/imports/validate` | `8 MiB` |
| `POST /api/v1/imports/commit` | `8 MiB` |
| `POST /api/v1/imports/workbook/validate` | `8 MiB` |
| `POST /api/v1/imports/workbook/commit` | `8 MiB` |
| `POST /api/v1/imports/availability-proposals/validate` | `8 MiB` |
| `POST /api/v1/imports/availability-proposals/commit` | `8 MiB` |

A body over its limit returns `413 request_body_too_large`.

## States and Transitions

Route-specific state values are defined by `backend/app/models.py` and `backend/app/schemas.py`.
Do not infer state names from UI labels.

## Failure Modes

- `400`: domain or provider validation failure.
- `401`: missing or invalid authentication or webhook signature.
- `403`: insufficient capability or ownership.
- `404`: tenant-scoped resource not found.
- `409`: state or version conflict.
- `413`: protected body exceeds its route limit.
- `422`: invalid JSON or Pydantic payload.
- `429`: rate limit exceeded.
- `503`: provider, dependency, or rate-limit storage unavailable.

## Verification Procedure

1. Start the API in `local` mode.
2. Open `http://localhost:8000/docs`.
3. Run endpoint tests with a dedicated test database.
4. Run frontend feature tests against the route contracts.

## Source Map

- Router assembly: `backend/app/api/api.py`
- Endpoint source: `backend/app/api/v1/endpoints/`
- Progression rules: `backend/app/scheduler/domain/progression.py`, service: `backend/app/services/progression_service.py`, endpoint: `backend/app/api/v1/endpoints/progression.py`
- Schemas: `backend/app/schemas.py`
- API tests: `backend/tests/`

## Related Documents

- [Backend Architecture](BACKEND_ARCHITECTURE.md)
- [Errors and Transactions](ERRORS_AND_TRANSACTIONS.md)
