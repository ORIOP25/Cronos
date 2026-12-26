# Professional Education Domain

## Purpose

This document describes the curriculum hierarchy and progress rules implemented by Cronos.

## Intended Reader

This document targets domain engineers, backend engineers, and product specialists.

## Prerequisites

Read the [Project Overview](../00_getting_started/PROJECT_OVERVIEW.md) and [Glossary](../00_getting_started/GLOSSARY.md).

## What the System Does

Cronos models an organization, course (*Curso*), class (*Turma*), subject (*Disciplina*), and ordered module (*Módulo*).

Each module stores `required_minutes` and an `order` within its subject.
A class-subject link binds a class, subject, grade level, and optional teacher.
A class-subject link also selects which modules of the subject the class takes.

A joint lesson group (*Junção*, "Aula conjunta") joins two or more class-subject links of one subject for a set of joint modules.
Every joint module shares the same effective teacher, equal hours, and the same relative order across all member classes; different joint modules in the group may have different teachers.
A link belongs to at most one group per subject, and a joint module must be selected on every member class.
Changing a joint group records one scheduler change and requires a new generation.
The interface configures it in "Disciplinas e Professores"; the glossary defines *Junção* and *Aula conjunta*.

## Why the Behavior Exists

Module-level minutes represent modular execution more accurately than a fixed annual subject total.
The scheduler uses remaining module minutes when it builds demand.
A class follows its own module plan for the current grade level.
The selection is stored on the class-subject link, which is keyed by grade level.

## Components and Ownership

| Responsibility | Implementation |
| :--- | :--- |
| Curriculum models | `backend/app/models.py` (`Course`, `Class`, `Subject`, `Module`) |
| Curriculum API | `backend/app/api/v1/endpoints/courses.py`, `classes.py`, `subjects.py` |
| Progress ledger | `backend/app/models.py` (`ProgressLedgerEntry`) |
| Progress services | `backend/app/services/class_service.py`, `teacher_service.py` |
| Module selection storage | `backend/app/models.py` (`class_subject_module`: optional `teacher_id`, `required_minutes`, `order`); `backend/app/scheduler/infrastructure/models.py` (`CurricularRequirement.planned`, `CurricularAssignment` keyed by `(organization_id, school_year_id, class_id, subject_id, teacher_id)`) |
| Per-module rules and resolution | [`class_modules.py`](../../backend/app/scheduler/infrastructure/class_modules.py), [`class_curriculum.py`](../../backend/app/scheduler/domain/class_curriculum.py) |
| Joint lesson rules and service | [`joint_lesson_policy.py`](../../backend/app/services/joint_lesson_policy.py), [`joint_lesson_service.py`](../../backend/app/services/joint_lesson_service.py) |
| Module selection read and write | `backend/app/services/class_service.py` |
| Retired-module rule | `backend/app/scheduler/domain/demand.py` (`close_retired_modules`) |
| Retired-module debt annulment | `backend/app/scheduler/domain/debt.py` (`debt_to_annul_for_retired_modules`); `backend/app/scheduler/infrastructure/occurrences.py` (`annul_retired_module_debt`) |
| Curricular projection | `backend/app/scheduler/infrastructure/curriculum.py` |
| Scheduler v1 curriculum | `backend/app/scheduler/infrastructure/models.py` (`CurricularAssignment`, `CurricularRequirement`, `CurricularExecution`, `CurricularDebt`) |
| Curriculum UI | `frontend/src/pages/Courses.jsx`, `CourseDetails.jsx`, `ClassDetails.jsx`, `ClassSubjects.jsx` |

## Data or Request Flow

1. An administrator creates a course and class.
2. An administrator creates subjects and ordered modules.
3. An administrator links subjects to a class and assigns a teacher.
4. An administrator selects which modules the class takes, per class and school year.
5. The scheduler reads the selected module minutes and execution ledger values.
6. Lesson logs and recovery delivery append ledger deltas.
7. The UI reports completed minutes, debt minutes, and percentage.

## Contracts and Invariants

- Module `required_minutes` must be greater than zero.
- Module order is unique within an organization and subject.
- A curricular requirement sequence is unique per assignment and greater than zero.
- Curricular requirement and debt minutes must be greater than zero.
- Remaining demand starts at the first incomplete module.
- Completed minutes cannot exceed the module requirement in progress views.
- Ledger entries use idempotency keys and preserve source evidence.
- A new subject on a class selects all its modules. A new module is not selected on any class.
- A selected module belongs to the subject of its class link.
- The scheduler projects one requirement per selected module with `sequence = order + 1`, using the teacher, hours and order of the class when it has its own (see the [scheduler README](../03_scheduler_engine/README.md)).
- On the page "Disciplinas e Professores", the button "Professor, horas e ordem por módulo" opens the editing of the selected modules of a subject. An empty teacher or hours field inherits the subject teacher or the catalogue hours. The own order is saved for all selected modules of the subject or for none. When the class has its own order and a module is ticked in the checklist, the server puts the new module after the others (`orders_for_added_modules`). "Repor" returns one module to the inherited values, and "Voltar à ordem do catálogo" returns the order. A module whose teacher is archived shows "Sem professor ativo", and a module without any teacher shows "Sem professor". If another module is ticked while the editing is open, it joins the editing with its own values and goes last in the own order; an unticked module leaves it. Users without edit permission see the values as text.
- Deselecting a module without executed credits deletes its requirement. Deselecting a module with credits keeps `planned = false` and closes it at the executed minutes.
- Deselecting is always allowed, including the last selected module. Generation then blocks with `CLASS_SUBJECT_WITHOUT_MODULES` until at least one module is selected.
- Re-selecting a module restores its catalogue minutes and counts its history again.
- Deselecting a module annuls its open debt, with or without credits. The annulment is an audited negative revision, so re-selecting does not restore it.
- Removing a subject from a class does the same for the whole subject: the given hours and lessons stay in the history, the open debt is annulled and the remaining hours leave the plan (`sync_curricular_projection`). A subject that only lost its teacher keeps its hours and debt.
- `class_subject_module` stores optional per-module `teacher_id`, `required_minutes`, and `order` (empty values inherit the class-subject link teacher or the catalogue hours and order), read through [`class_modules.py`](../../backend/app/scheduler/infrastructure/class_modules.py) and split per teacher through [`class_curriculum.py`](../../backend/app/scheduler/domain/class_curriculum.py).
- `curricular_assignment` is unique per `(organization_id, school_year_id, class_id, subject_id, teacher_id)`, so one class subject can hold multiple teacher assignments.
- A joint lesson group has at least two member classes of the same subject. Every joint module has the same effective teacher, equal hours, and the same relative order across all member classes; different joint modules may have different teachers ([`joint_lesson_policy.py`](../../backend/app/services/joint_lesson_policy.py), [`joint_lesson_service.py`](../../backend/app/services/joint_lesson_service.py)).
- A joint module is selected on every member class. Deselecting a joint module returns `409 JOINT_MODULE_LOCKED` until it leaves the group.
- A module or class with executed minutes cannot enter or leave a joint group (`409 JOINT_MODULE_STARTED` or `JOINT_CLASS_STARTED`).
- A member link belongs to at most one joint group per subject. A class/subject link, a member class and a joint module in use return `409 resource_in_use`.
- A new class subject and a CSV assignment select every module of the subject.
- The migration selects every module for the existing links.
- History replay uses the catalogue module minutes, so a retired module stays valid.
- Class and teacher progress count only the selected modules.

## States and Transitions

Progress moves from required minutes to completed minutes or debt minutes.
Recovery delivery reduces outstanding debt through a linked execution record.
A module moves between selected and unselected on the class-subject link.
Deselecting a module without credit drops its requirement at the next projection.
Deselecting a module with credit keeps the requirement closed at its executed minutes.
Reselecting a module restores its catalogue minutes and counts its history again.
Planning and progress reads use the live selection, so a change applies before the next projection.

## Failure Modes

- Invalid module order or minutes return validation errors.
- A class cannot update progress for a module outside its curriculum, including a deselected module.
- A module of another subject returns `400 bad_request`. A module of another organization returns `404 resource_not_found`.
- A class subject without a selected module blocks generation with `CLASS_SUBJECT_WITHOUT_MODULES`.
- Deselecting a module never erases its execution history.
- A cross-organization relationship fails scoped validation.

## Verification Procedure

1. Open `/courses` as an administrator.
2. Create or open a class.
3. Open `/courses/:courseId/classes/:classId/subjects`.
4. Inspect module totals and progress counters.

## Source Map

- Models: `backend/app/models.py`
- Scheduler v1 models: `backend/app/scheduler/infrastructure/models.py`
- Schemas: `backend/app/schemas.py`
- Curriculum endpoints: `backend/app/api/v1/endpoints/classes.py`, `courses.py`, `subjects.py`
- Curricular projection: [`curriculum.py`](../../backend/app/scheduler/infrastructure/curriculum.py), [`class_modules.py`](../../backend/app/scheduler/infrastructure/class_modules.py), [`class_curriculum.py`](../../backend/app/scheduler/domain/class_curriculum.py)
- Joint lessons: [`joint_lesson_policy.py`](../../backend/app/services/joint_lesson_policy.py), [`joint_lesson_service.py`](../../backend/app/services/joint_lesson_service.py)
- Retired-module rule: `backend/app/scheduler/domain/demand.py`
- Retired-module debt annulment: `backend/app/scheduler/domain/debt.py`, `backend/app/scheduler/infrastructure/occurrences.py`
- Tests: `backend/tests/integration/committed/test_module_progress.py`, `backend/tests/integration/committed/test_class_subjects.py`, `backend/tests/integration/committed/test_scheduler_v1_class_module_selection.py`

## Related Documents

- [School Configuration](SCHOOL_CONFIGURATION.md)
- [Lesson Execution](../04_operational_features/LESSON_EXECUTION.md)
- [Data Model](../01_system_architecture/DATA_MODEL.md)
