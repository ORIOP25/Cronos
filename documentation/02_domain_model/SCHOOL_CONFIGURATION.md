# School Configuration

## Purpose

This document describes school-year settings, schedule priorities, the public class timetable link, the free rooms link, lunch rules, calendar events, rooms, and timeslot generation.

## Intended Reader

This document targets backend engineers and frontend engineers maintaining configuration features.

## Prerequisites

Read [Data Model](../01_system_architecture/DATA_MODEL.md) and the [Scheduler Engine](../03_scheduler_engine/README.md).

## What the System Does

Administrators configure dates, repair stability, schedule priorities, lunch rules, calendar events, rooms, and the weekly timeslot grid.

The scheduler reads these values during preflight and generation.

## Why the Behavior Exists

The configuration defines the legal planning interval and available resources for each organization.
State-version events detect changes that can invalidate a published schedule.

## Components and Ownership

| Area | Implementation |
| :--- | :--- |
| School settings | `organization_settings`, `backend/app/services/settings_service.py` |
| Grid settings | `organization_grid_settings`, `backend/app/api/v1/endpoints/org_settings.py` |
| Calendar events | `school_calendar_event`, `org_settings.py` |
| Internship flows | `school_calendar_event_class`, `backend/app/services/internship_flow_service.py` |
| Foundation status | `organization.foundation_status`, `backend/app/services/foundation_service.py` |
| Foundation draft | `organization_foundation_draft` (payload, version, current step) |
| Rooms | `backend/app/api/v1/endpoints/rooms.py` |
| Room types | `room_type`, `backend/app/services/room_type_service.py`, `backend/app/api/v1/endpoints/room_types.py` |
| Timeslots | `backend/app/api/v1/endpoints/timeslots.py` |
| Class availability | `class_availability`, `backend/app/services/class_availability_service.py`, `backend/app/api/v1/endpoints/classes.py` |
| Configuration UI | `frontend/src/pages/SchoolConfig.jsx` |

## Data or Request Flow

1. An administrator opens `/config`.
2. The frontend reads school, grid, calendar, room, and timeslot data.
3. The administrator changes a validated value.
4. The API persists the value and records scheduler impact.
5. Grid regeneration replaces timeslots atomically when preflight permits it.

## Contracts and Invariants

Administrators set eleven organization-wide schedule priorities in the **Prioridades do horário** tab beside the timetable grid. Each criterion has five levels from **Ignorar** to **Prioridade máxima**. The twelfth criterion, finishing the modules early, stays fixed at the top level and has no control. Recommended values are loaded from the schedule-priorities API and remain in effect until changed; resetting the form restores those defaults locally, and only **Guardar prioridades** persists them. Teachers cannot view or edit this tab. The values survive a school-year soft reset.

Saving changed priorities invalidates a pending proposal. Saving identical values leaves it current. Mandatory rules such as blank availability blocks, minimum presence, lunch, room type, and school-year dates remain binding at every priority level. The proposal summary compares all twelve measured criteria with the published schedule when one exists; initial generation shows proposal values only. If a proposal could not follow the configured priorities, its warning says so and suggests lowering some criteria before generating another proposal. It does not claim the result follows recommended values. Availability measures count minutes in **Adicionais** and **Cargos** blocks; see [Marcas de disponibilidade](#marcas-de-disponibilidade). Gap and preference minutes are displayed as hours, while the summary retains the backend's measured values.

- `school_hard_end_date` cannot precede `school_start_date`.
- The school-year start, preferred end, and hard end persist together before scheduler audit events flush the transaction.
- Calendar changes preserve `start <= preferred <= hard end` without an invalid intermediate write.
- `repair_stability_window_days` stays between 0 and 60.
- An unset `repair_stability_window_days` (no settings row or a null value) means `DEFAULT_REPAIR_WINDOW_DAYS` in [`task_keys.py`](../../backend/app/core/task_keys.py). The planning snapshot, the readiness fingerprint, and the grid change use the same value.
- No published lesson inside the stability window changes, and no lesson is inserted there. Two exceptions remove lessons instead. A future lesson that a school or class closure, or a hard unavailability of its teacher, a class or its room, makes impossible is removed, and its hours go after the window. A module-selection change removes that assignment's excess future lessons (D12 in the [Class Module Selection Tech Spec](CLASS_MODULE_SELECTION_TECH_SPEC.md)). A school that needs other changes there lowers the window. A generation that only fits by changing the window fails. A past lesson that nobody logged and the curriculum cannot hold stays as history without credit and adds a warning (W22). Progress credit or open debt that the window cannot absorb fails before the search, with `PROTECTED_LESSON_EXCEEDS_CURRICULUM` or `DEBT_EXCEEDS_RECOVERY_CAPACITY` in [`snapshot.py`](../../backend/app/scheduler/infrastructure/snapshot.py). Open debt of a module deselected from a class is annulled when the selection is saved, so it does not reach this check (D13 in the [Class Module Selection Tech Spec](CLASS_MODULE_SELECTION_TECH_SPEC.md)).
- `automatic_holidays_enabled` refreshes national holidays for the school period.
- Lunch start and end must appear together.
- Lunch end must follow lunch start.
- Lunch minimum duration cannot exceed the configured window.
- Rooms and subjects reference a required room type owned by the same school; validators and scheduler rules compare the canonical room-type ID.
- Each school owns its room types in `room_type`; foundation completion creates the initial ones defined by `DEFAULT_ROOM_TYPES` in `backend/app/services/room_type_service.py`.
- Exactly one active Normal type exists per school and it can neither be renamed nor removed.
- A room type name is unique per school ignoring case and accents.
- A room type in use by an active room or subject cannot be removed; one kept only by archived objects is archived and restored by creating the same name.
- Calendar events use `national_holiday`, `school_break`, `exam_period`, `other`, or `internship_flow`.
- A calendar event with a `school_year_start_year` other than the planned school year blocks no day and no class in the planning snapshot or the generation fingerprint. Events without a school year apply to every year.
- Only an `internship_flow` event can link classes.
- Internship impact previews reference published v1 `lesson_id` values and protect completed execution.
- Applying an internship flow withdraws affected lessons durably through `SchedulerLessonLogV1.withdrawn_at`.
- Withdrawn lessons remain in version history and are excluded from operational scheduling and weekly submission requirements.
- Each withdrawn lesson also receives an `OCCURRENCE` log with a `GAP` decision, so the absence appears in `/absences`.
- Withdrawn lessons are not carried into a new version. Their absences stay listed on the version that withdrew them.
- A class linked to an internship flow has no lessons on the flow's start and end dates, or on any date between them, in the schedule after the flow, after every later update, and after a new generation. The withdrawn hours are re-placed outside the flow.
- Foundation status is `NOT_STARTED`, `IN_PROGRESS`, or `COMPLETED`.
- A `class_availability` row stores Aulas or Adicionais; see [Class Availability](#class-availability).
- Saving class availability replaces the class grid in the version visible on `on_date`.
- Grid regeneration and grid changes copy class rows by block signature, like teacher rows. A school rule keeps hours, not periods, so a grid change asks nothing about rules.

## States and Transitions

Configuration changes produce scheduler state scopes: `FUTURE_IMPACTING`, `PAST_ONLY`, `NO_OP`, or `INACTIVE_RESOURCE`.
Grid replacement is blocked when scheduler lifecycle rules do not permit it.
Foundation moves from `NOT_STARTED` to `IN_PROGRESS` on the first draft write and to `COMPLETED` on completion.

## Failure Modes

- Invalid date or lunch payload returns `422`.
- A protected grid cannot regenerate.
- A missing hard end date blocks scheduler preflight.
- A room or timeslot outside the tenant is rejected.

## Verification Procedure

1. Open `/config` as an administrator.
2. Save valid school dates and lunch settings.
3. Add a calendar event.
4. Regenerate the grid only when preflight allows it.
5. Run configuration and scheduler preflight tests.

## Source Map

- Models: `backend/app/models.py`
- Schemas: `backend/app/schemas.py`
- Settings router: `backend/app/api/v1/endpoints/org_settings.py`
- Room router: `backend/app/api/v1/endpoints/rooms.py`
- Timeslot router: `backend/app/api/v1/endpoints/timeslots.py`
- Class availability service: `backend/app/services/class_availability_service.py`
- Tests: `backend/tests/integration/committed/test_org_settings_endpoints.py`, `backend/tests/integration/committed/test_timeslots_crud.py`

## Foundation and School Configuration Boundary

Foundation is the first configuration boundary for a new organization.
It collects the calendar period, active weekdays, opening and closing times, slot duration, breaks, and lunch interval.
A new organization starts from the proposed default grid defined in [`foundationModel.js`](../../frontend/src/features/foundation/foundationModel.js).
A saved draft and an existing configured grid keep their stored values.
The first step includes the optional `Data preferencial de fim` beside the school start and hard end dates.
When provided, the preferred date must fall within the school period.
Drafts preserve this date. The confirmation summary displays it, and completion persists it in the scheduler school year.
Completion validates the complete snapshot and generates the initial timeslot grid.

The `/config` pages manage later operational configuration, such as school years, curriculum, staff, rooms, and other resources.
Do not use `/config` as a replacement for Foundation when `foundation_status` is not `COMPLETED`.

The readiness service then checks the cumulative bases needed for generation:

1. active class;
2. module with positive required minutes;
3. active teacher membership with teaching capability;
4. valid class-subject link with an active competent teacher;
5. compatible room;
6. possible teacher availability.

Foundation creates the weekly timeslot grid. It is not a public readiness step;
final prevalidation still blocks generation with `MISSING_TIMESLOTS` when the grid
is missing.

## Class Availability

Administrators set a weekly availability grid for each class, like the teacher grid.
The marks are **Aulas** and **Adicionais**; an empty block is not available.
A class that never saved a grid is available at every hour.
Only an administrator reads or writes the class grid.

The scheduler reads the class grid as hard and soft unavailability.
For a class with a saved grid, an empty block is hard and an Adicionais block is soft.

Saving, copying, and CSV import replace the whole grid of a class in the visible grid version.
A changed save bumps the planning revision, so a pending proposal becomes stale.
That happens only for a class with at least one class-subject link (`active_resource`).
A class without links does not invalidate the proposal.

Grid regeneration and grid changes treat class rows like teacher rows.
A block with the same signature keeps the class mark.
A changed block requires an administrator decision.
See the [Class Availability Tech Spec](CLASS_AVAILABILITY_TECH_SPEC.md) and the [Scheduler Engine](../03_scheduler_engine/README.md).

## Tipos de sala da escola

Each school owns the list of room types it uses. Foundation completion creates the
initial types defined in `backend/app/services/room_type_service.py`, with exactly
one Normal type. Only an administrator reads or writes the list, through
`/api/v1/room-types` (see the [API Reference](../05_backend_api/API_REFERENCE.md)).

The administrator creates a type, renames one, or removes one. Names are compared
ignoring case and accents, so `laboratorio` collides with `Laboratório`. The Normal
type is fixed: it can neither be renamed nor removed. A type still used by an active
room or subject cannot be removed, and the response names the blocking rooms and
subjects. A type kept only by archived objects is archived; creating the same name
again restores it with the same identity and name. Editing the types records no
scheduler change.

Rooms and subjects require a school-owned `room_type_id`; the legacy enum columns have been removed. API reads return the type referenced by that ID (see the [API Reference](../05_backend_api/API_REFERENCE.md)).

## Sala da turma

Each class may have a home room, the room it keeps whenever a lesson does not need its own room. A class without one is Automática (`home_room_id` null). The administrator sets it in the class update (`PATCH /api/v1/courses/{course_id}/classes/{class_id}`, see the [API Reference](../05_backend_api/API_REFERENCE.md)). Only an active room of the same school qualifies, and the room must have at least as many seats as the class has students when it is set. Two classes may share a home room. Removing a room sets its classes back to Automática.

## Presença dos professores

The administrator sets an optional presence rule on each teacher.
The rule has three parts: whether the teacher must have a lunch break, a minimum
of whole hours per presence, and a maximum gap inside a presence.
A presence is the morning or the afternoon, split by the lunch break the engine
chooses for that teacher on that day; without lunch the whole day is one presence.
`lunch_required` defaults to `true` and is independent of the minimum.
`minimum_hours` and `max_gap_hours` are either both empty or both set.
The minimum is between 1 and 12 hours and the maximum gap is between 0 and 12
hours; the 12-hour ceiling is technical, not a product limit.
The rule is optional and a new teacher starts without a minimum (D01, D05, D06).

The rule belongs to the teacher and stays across school years and grid versions.
Only an administrator changes it, with `PUT /api/v1/teachers/{teacher_id}/presence`.
The value lives on the `teacher` table (`lunch_required`,
`minimum_presence_hours`, `maximum_presence_gap_hours`) with the paired and
range checks.
A real change counts as an availability change: if the teacher has an assignment,
it bumps the input revision and the readiness fingerprint, so a pending proposal
becomes stale.
Changing the rule of a teacher without assignments does not stale a proposal
(D15).
Write the rule through the API; the columns are the source of truth.

The "Presença na escola" section of the Equipa "Editar disponibilidade" modal
edits the rule, above the availability grid. It reads
`GET /api/v1/teachers/{teacher_id}/presence` by the `teacher.id`, not the
membership id. The section stays disabled until that read finishes, so a default
value never overwrites the stored rule (T08). "Guardar disponibilidade" saves
each changed part in its own request, the presence rule and the grid. A part
that succeeds stops being pending even when the other fails, and the message
names the part that was not saved. The Equipa list shows "Sem almoço" and
"Mín. {N}h · furo {M}h" when they apply.

## Horário público das turmas

The **Horário público** tab turns the school's public class timetable link on or off. The link starts off.
Turning it on the first time creates a secret link `/horario/{token}`; turning it off and on again keeps the same link.
**Gerar novo link** asks for confirmation and replaces the link at once: the old one stops working.
The switch is not scheduler state: it never makes a proposal stale. Deactivating the school turns the link off.
The rules live in the [Tech Spec — Horário público das turmas](PUBLIC_CLASS_TIMETABLE_TECH_SPEC.md); the tab is `frontend/src/features/schoolConfig/PublicTimetableSection.jsx`.

The **Salas livres** tab sits right after the public timetable. It uses the same link controls and its own secret link `/salas-livres/{token}`. It starts off; turning it on creates its own token, and **Gerar novo link** replaces it. The page text is: "Uma página sem conta mostra as salas livres de cada dia. Não mostra turmas, professores nem disciplinas." The link is separate from the public class timetable: one token never opens the other page. A room that a rule forbids only to some teachers, classes, subjects or courses stays in the list. This switch is not scheduler state. Deactivating the school turns both links off. The shared section is `frontend/src/features/schoolConfig/PublicLinkSection.jsx`; the tabs are `PublicTimetableSection.jsx` and `FreeRoomsSection.jsx`.

## Sumários e aprovação de aulas

A school turns two switches on or off in `/config`, tab "Sumários e aprovação". Both start on, as before.

| Switch | On | Off |
| :--- | :--- | :--- |
| Sumários no Cronos (`lesson_logs_enabled`) | Teachers and administrators record "Aula dada". | Nobody records "Aula dada". The teacher sees the schedule and can still report an absence. Only absences without a decision block generation, and a grid change no longer needs a log on past lessons. |
| Aprovação de aulas (`lesson_approval_enabled`) | A teacher's "Aula dada" waits for the administrator. | A teacher's "Aula dada" counts at once. |

Turning the lesson logs off turns approval off in the same save. Approval cannot be on while the lesson logs are off (`422 lesson_approval_requires_logs`).
Turning either off while lessons wait for approval is refused with `409 lesson_approvals_pending` and the list of waiting lessons.
Toggling `lesson_logs_enabled` while a generation job is active is refused with `409 conflict`.
Turning lesson logs off while unsettled past lessons or substitutions would count returns `409 lesson_credit_confirmation_required` with `{lessons, minutes}`; repeating the request with `confirm_lesson_credit: true` saves the switch and settles them automatically.
Turning lesson logs back on runs automatic settlement first so already-past lessons keep their credit and only subsequent lessons require logs.
While lesson logs are off, past published lessons and substitutions count automatically on an hourly schedule (`scheduler.v1.settle_planned_credit`) and before scheduler or curriculum triggers.
Saving only these switches is not scheduler state: it records no planning revision. Omitted fields keep their value.
The rules, error codes and screens are in [Lesson Approval and Progress](../04_operational_features/LESSON_APPROVAL_AND_PROGRESS.md).

## Marcas de disponibilidade

Teachers and classes use school marks, defined in [`availability_marks.py`](../../backend/app/scheduler/domain/availability_marks.py).

- **Aulas**: the preferred hours.
- **Adicionais**: the generator uses them when the lessons do not fit otherwise.
- **Cargos** (teachers only): hours kept for roles; for lessons they count like Adicionais.
- Empty: no lesson, when the teacher or class saved a grid. Without a saved grid, every hour is available.

The teacher grid also offers **Dia completo**, the two-week alternation (**Alterna de 15 em 15 dias**) and a lunch time per day.
When a shared hour is contested, the teacher or class with the least availability takes it first, while it stays on pace. See the [Scheduler Engine](../03_scheduler_engine/README.md#key-behaviors).

## Edifícios

A school always has at least one building. Each building has its rooms and, unless it is a venue without its own grid, its timetable grid.
The administrator creates buildings in the **Grelha horária** tab of `/config` and sets one travel time between buildings for the school.
Each class and room belongs to a building. On the class page, a class can spend some weekdays in another building, between two dates.
With one building, the screens do not show the word, except **Criar edifício**.
A building with classes, rooms, class building days, a grid version or future lessons cannot be removed, and neither can the only building.

**Tipos de sala** also offers **Mover salas e disciplinas para…**, which moves a non-Normal type into another type and removes it.

## Horas das turmas

The **Horas das turmas** tab of `/config` holds the daily and weekly class limits, the **Evitar dias curtos** switch with its three minimums, and up to two lunch turns per building. The screen shows hours; the API stores minutes. An empty limit means no limit. A building without turns keeps the school's lunch window. One **Guardar** replaces the whole configuration through the [class hours endpoint](../05_backend_api/API_REFERENCE.md#class-hours).

- A school that completes Foundation starts with 7 hours per day and 35 per week, short days off and no lunch turns ([`foundation_service.py`](../../backend/app/services/foundation_service.py)). Other schools have no limit until they set one.
- The minimum in each part counts twice against the daily limit, because it applies to the morning and to the afternoon.
- The pending proposal lists the accepted short days, and the gaps that a day swap opens, under **Exceções** and the rules it did not meet under **Regras não cumpridas**.

## Regras da escola

The **Regras** page (`/school-rules`) holds the dated rules of the school. Each rule reads as one sentence: what applies, to whom and when. A rule has a kind, targets, a strength, a status and an author. A rule stores hours of the day or the whole day, not timetable periods. The [Scheduler Engine](../03_scheduler_engine/README.md#key-behaviors) describes how the engine applies rules.

The strength is **Obrigatória** or **Preferência**. Only **Sala preferida**, **Equilíbrio entre turmas** and **Prioridade entre turmas** accept **Preferência**; every other kind is always **Obrigatória**. A **Preferência** never forbids a lesson; it guides the choice.

The status is **Ativa**, **Desligada** or **Por confirmar**. Outside its dates, an active rule is **Ainda não começou** or **Terminou**; that state is computed, not saved, and ended rules stay under **Histórico**. A rule that is **Por confirmar** is not applied and appears in a warning.

A rule reaches teachers, classes, subjects, modules, courses, rooms or buildings. Some kinds accept classes as an exception (**Todas exceto estas**). A rule applies always, between two dates, on weekdays, on single dates, or every 15 days from a start date. The form asks only the fields of the chosen kind.

A rule saves how many targets it had (`target_count`). If a target is deleted, the rule has fewer targets than saved and becomes **Por confirmar** until someone saves it again. An archived target stays on the rule, and the preflight warns about it.

- A maximum of hours or days is never exceeded. A minimum is a request: the proposal lists what is missing under **Regras não cumpridas**, and the timetable stays valid.
- With proportional hours, a week with fewer school days asks only for its share. The preview lists those weeks with the values the server computes.
- A block exception changes only subjects that already have block rules, on its dates. Shorter blocks appear under **Exceções** in the proposal.
- **Sem aulas de uma disciplina** can name one module: only that module waits, and the modules after it wait too because the order never changes.
- **Disciplina só em certas horas** keeps a subject inside some hours. A weekday that no such rule covers has no lessons of the subject. It accepts weekdays and a date range, not single dates.
- **Aulas ao mesmo tempo** limits how many teachers give the chosen subjects at the same time.
- **Equilíbrio entre turmas** (one teacher, two or more classes, the largest difference per week, 1 hour by default) and **Prioridade entre turmas** (the classes that come first for one or more teachers) are only preferences. They only change the order of the lessons and forbid none. The school can save one only when a chosen teacher teaches each chosen class. See the [scheduler guide](../03_scheduler_engine/README.md).
- **Sala obrigatória**, **Sala preferida**, **Sala reservada** and **Sala proibida** apply to teachers, subjects, classes or courses. Preferred rooms have an order. **Exceção de sala** allows other rooms, or a room without computers, on its dates.
- A room has a number of computers and the courses that prefer it (**Salas**). A subject can require computers (**Disciplinas**).
- Hours that no allowed room can take stay unplaced with their cause; the timetable stays valid.

## Grupos de alunos

The **Grupos** tab of the **Regras** page (`/school-rules?tab=grupos`) holds student groups. A group has a name, a teacher, a room, a weekly time, lessons per day (1 or 2), optional start and end dates, and one or more member classes. Each member class carries only the number of students in the group, never names; the total must fit the room, and the count of a class must not exceed its size. See the [API Reference](../05_backend_api/API_REFERENCE.md#student-groups) for the fields and limits in [`StudentGroupWrite`](../../backend/app/schemas.py), and the [Scheduler Engine](../03_scheduler_engine/README.md#key-behaviors) for how its lessons are placed.

A group may be linked to a subject (**Disciplina ligada**). By default every member class is linked: that class has the subject at the same hour and its group students leave to the group lesson. A class can stay outside the link (**fora da ligação**); the group lesson then falls when that class has no lessons. Saving refuses an impossible group with `409 group_impossible` when a teacher would need to be in two places at once, such as the group teacher teaching a linked class or one teacher teaching two linked classes that are not in a joint lesson group. The form offers **Tirar da ligação** or **Criar outro grupo** as ways out.

**A group should have an end date.** Without `ends_on`, the engine plans the group until the class assignment end date (`assignment_end_date` in [`candidate.py`](../../backend/app/scheduler/domain/candidate.py)): the preferred end date in a full generation and in an update, unless every class is authorized past it, when it is the hard end date. It also gets hours on days on which a class has no other lesson. A group with a deleted member class or an archived resource shows **Por confirmar** and is left out of generation until someone edits and saves it.

## Cargos e reuniões

The **Cargos e reuniões** tab of `/config` holds role types, role settings and meetings.

- Each school starts with the role types in `DEFAULT_ROLE_TYPES` of [`foundation_service.py`](../../backend/app/services/foundation_service.py). The initial types are fixed; the school adds others.
- Role settings are the weeks per year (40) and the margin a role gives to lessons (50%).
- Weekly role hours are the annual hours divided by the weeks. The administrator sets them per teacher in **Equipa**; the DSD workbook also imports them.
- A **protected** role has fixed weekly blocks where the teacher never teaches. A role that is not protected keeps the part outside the margin free, without fixed blocks.
- A meeting has a date, a time and participants: all, a list, or all except a list. Participants do not teach during it.
- A meeting over published lessons shows them first and asks for confirmation. Confirming withdraws them as absences without substitute. Removing the meeting does not restore them. The preview also lists the group lessons of participating teachers at the same hour, which stay in the timetable.

The class page sets the **Diretor de turma** and the course page the **Diretor de curso**.

## Publicar por períodos e eSchooling

Two school-level switches in `/config` control schedule visibility and eSchooling preparation. Both start off (`false`).

- **Publicar por períodos** (`/config?tab=publication`, `0030_schedule_publication`): when off, the whole approved school year is visible as before. When on, teachers, students, and public links (`/horario/:token`, `/salas-livres/:token`) see only up to the last published day (`published_until`). Regenerating the schedule protects published weeks together with the stability window; any unavoidable change or deferred debt inside the published period is listed openly on the proposal before approval.
- **Passar horários para o eSchooling** (`/config?tab=eschooling`, `0032_eschooling_option`): when off, the eSchooling area does not appear on **Exportar** (`/exports`). When on, **Exportar** shows the lesson list, grouped missing external codes/process numbers (editable inline through the existing entity routes), items for manual handling (**Tratar à mão**), changes since the last pass, and **Marcar como passado**. The official `.xlsx` file waits for the school template (`A01`).

## Related Documents

- [Professional Education](PROFESSIONAL_EDUCATION.md)
- [Scheduler Engine](../03_scheduler_engine/README.md)
- [Scheduler V1 Technical Specification](../03_scheduler_engine/SCHEDULER_V1_TECH_SPEC_V2.md)
