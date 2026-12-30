# Glossary

## Purpose

This document defines technical abbreviations, controlled vocabulary, and domain-specific Portuguese terms used in Cronos documentation.

## Intended Reader

This document targets all engineers and technical writers.

## Controlled Vocabulary Standard

In accordance with ASD-STE100, technical concepts have single approved terms. Portuguese domain terms remain in their native form to match educational legislation and user interface labels.

## Domain Terms (Portuguese)

| Term | English Translation | Definition |
| :--- | :--- | :--- |
| **Ensino Profissional** | Professional Education | Vocational secondary education in Portugal, structured around modular course plans. |
| **Equipa** | Team | The organization membership view where administrators manage staff members and invites. |
| **Turma** | Class / Student Group | A cohort of students enrolled in a specific year and course. |
| **Módulo** | Module | A self-contained instructional unit with a defined instructional time requirement. |
| **Módulo selecionado** | Selected module | A module marked for a class/subject link in the current school year. Only selected modules are planned and counted in progress. |
| **Módulo retirado** | Retired module | A module deselected on a class/subject link. With executed history it stays closed at the executed minutes and receives no new credit. Deselecting it annuls its open debt, which re-selecting does not restore. |
| **Aula conjunta** | Joint lesson group | A subject, two or more member class/subject links, and a set of joint modules. A link belongs to at most one group. The domain also uses the term junção. Use Aula conjunta in the interface. |
| **Aula conjunta** | Joint lesson | A lesson of a joint group, taught to every member class at the same time, by one teacher, in one room. Each member class has one sibling lesson row. |
| **Módulo conjunto** | Joint module | A module of a joint lesson group. It must be selected on every member class and is taught to all of them together. |
| **Sumário** | Lesson Log | Formal record of lesson execution, topics taught, and student attendance entered by a teacher. |
| **Sumários no Cronos** | Lesson logs switch | School switch in `/config`. Off means nobody records "Aula dada" in Cronos. Turning it off also turns off Aprovação de aulas. |
| **Aprovação de aulas** | Lesson approval switch | School switch in `/config`. Off means a teacher's "Aula dada" counts at once, without administrator approval. |
| **Contada automaticamente** | Counted automatically | Published lesson or substitute block settled automatically as `COMPLETED` when Sumários no Cronos is off. |
| **Horas já dadas antes do Cronos** | Hours given before Cronos | Module hours taught before the first published schedule, imported once under origin `opening:{year_id}:{class_id}:{module_id}`. |
| **Número de processo** | Process number | Optional unique text identifier per school on a teacher (`teacher.process_number`), preserving leading zeros for imports. |
| **Plano da escola (DSD)** | School plan workbook (DSD) | School `.xlsx` workbook (`DSD`, `Matrizes`, and `Abreviaturas` sheets) imported in `/imports`. |
| **Falta** | Absence | Record of teacher absence for a scheduled lesson block. |
| **Substituição** | Cover / Substitution | Arrangement assigning a replacement teacher or subject to an absence block. |
| **Código do eSchooling** | External code | Optional code of a class, subject, room or class subject in the school's other system. A class or room code is unique in the school; the code of a class subject overrides the subject code for that class. |
| **Bloco** | Schedule Block | A weekly timetable slot, or a dated slot assigned to a class, subject, teacher, and room. Under **Blocos de aulas**, a run of consecutive lessons of one subject with no grid period of that building between them. |
| **Horário** | Schedule / Timetable | The weekly distribution of schedule blocks across classes and teachers. |
| **Fundação (Foundation)** | Foundation | Required ten-step organization setup that validates the calendar and generates the initial timeslot grid. |
| **Professor competente** | Competent teacher | Active teacher assigned to a subject with the required competency. |
| **Disponibilidade** | Availability | The school marks of a teacher per weekly block: Aulas, Adicionais, Cargos or empty. A teacher who never saved a grid is available at every hour. The teacher page is "Minha Disponibilidade". |
| **Disponibilidade da turma** | Class availability | The same marks per class block, without Cargos. Optional. |
| **Aulas** | Lesson mark | Availability mark for the preferred lesson hours. |
| **Adicionais** | Additional mark | Availability mark used when the lessons do not fit otherwise. |
| **Cargos** | Role hours | As a mark, hours a teacher keeps for roles. As a record, a teacher's annual hours of a role type. |
| **Dia completo** | Full day | Button, or proposal field, that marks every block of a day as Aulas. |
| **Semana 1 e 2** | Alternation weeks | The two availability grids of a teacher who alternates every two weeks, counted from a start date. |
| **Edifício** | Building | A school site with its rooms and, usually, its own timetable grid. A venue without a grid uses the grid of the class's building. |
| **Cargo protegido** | Protected role | Role with fixed weekly blocks where the teacher never teaches. |
| **Margem** | Role margin | School percentage of a non-protected role that can yield to lessons. |
| **Reunião** | Meeting | Dated block that occupies its participants and counts toward a role. |
| **Diretor de turma** | Class director | Teacher the school names on the class page. |
| **Diretor de curso** | Course director | Teacher the school names on the course page. |
| **Proposta de disponibilidade** | Availability proposal | A teacher's submitted availability in the school's `PROPOSTAS` workbook. |
| **Sala da turma** | Class home room | The room a class keeps whenever a lesson does not need its own room. An unset home room is "Automática". Set on the class page by administrators. |
| **Mudança de sala evitável** | Avoidable room change | A class changes room between two consecutive lessons of the same day, and neither lesson needs its own room. The proposal shows the count. |
| **Tipo de sala** | Room type | A room type owned by one school, managed by administrators in `/room-types`. Foundation creates the initial types, including a fixed Normal type. No two types of a school share a name, compared with case and accents folded, and archived types count: creating a type with the name of an archived one restores it instead of adding a duplicate. |
| **Presença** | Presence | A teacher's morning or afternoon, split by the lunch break the engine chooses that day; without lunch the whole day is one presence. Each presence has zero hours or at least the teacher's minimum. |
| **Tempo máximo sem aulas** | Maximum gap | Maximum hours without a lesson allowed inside one presence, set per teacher together with the minimum hours per presence. The technical field remains `max_gap_hours`. |
| **Prioridade do horário** | Schedule priority | One of the organization-level criteria that administrators can rank from Ignorar to Prioridade máxima; it guides constructive schedule generation and is measured in the proposal summary. If construction cannot follow the priorities, the proposal says so without claiming it used recommended values. Mandatory rules remain binding. |
| **Progressão** | Progression | Read-only page and API report of hours, pace and risk per class, subject, module and teacher. Without an active schedule version it is an estimate. |
| **Autorização de prazo** | Deadline authorization | Per-class authorization that lets a class finish after the preferred end date, up to the hard end date. Grant and revocation record who acted and when. |
| **Acaba a tempo** | On track | Progressão risk label (`ON_TRACK`) when remaining hours fit by the preferred end date. |
| **Precisa de mais dias** | Needs extension | Progressão risk label (`NEEDS_EXTENSION`) when remaining hours fit only by the hard end date. |
| **Não cabe** | Does not fit | Progressão risk label (`DOES_NOT_FIT`) when a remaining module has no active teacher, the class has no school days, an authorized class has published unplaced minutes, or capacity until the hard end date is short. |
| **Regra da escola** | School rule | A dated rule on the **Regras** page (`/school-rules`) that states what applies, to whom and when. See [School Configuration](../02_domain_model/SCHOOL_CONFIGURATION.md#regras-da-escola). |
| **Por confirmar** | To confirm | Status of a rule or group that is not applied until someone confirms it. A rule enters it when it loses a target; a group shows it when a class was removed or a resource archived. |
| **Obrigatória / Preferência** | Required / Preference | Strength of a school rule. A **Preferência** (sala preferida, equilíbrio entre turmas, prioridade entre turmas) guides choices without forbidding lessons; every other kind is **Obrigatória**. |
| **Disciplina tecnológica** | Technological subject | Subject marked under **Blocos de aulas** on the subject form. Marking it suggests recommended block limits, and room rules can count only technological subjects. |
| **Exceção aos blocos** | Block exception | Rule type whose sentence starts **Exceção de blocos**. On its dates it changes the block limits of subjects that already have block rules. |
| **Disciplina concentrada** | Concentrated subject | Subject setting **Concentrada**: the teacher finishes the subject in one class before starting it in the next. |
| **Turno de almoço** | Lunch turn | One of up to two lunch intervals a building sets in **Horas das turmas** (`/config`). A class with lessons in both shifts keeps one of its building's turns free. |
| **Dia curto** | Short day | A class day below the minimums of **Evitar dias curtos** in **Horas das turmas**. Unavoidable short days appear under **Exceções** as **Dia curto**. |
| **Prioridade entre turmas** | Class priority | Preference rule where the **Turmas que passam à frente** come first for a teacher. It changes only the order of lessons and forbids none. |
| **Grupo de alunos** | Student group | A group on the **Grupos** tab of **Regras** (`/school-rules?tab=grupos`): students from one or more classes, with a teacher, room and weekly hours. Only student counts are written, never names. |
| **Aula de grupo** | Group lesson | A lesson of a student group, shown as **Aula de grupo** in timetables. It is not a module lesson: it has no credit, sumário, approval or debt. |
| **Disciplina ligada** | Linked subject | The subject chosen for a student group. A linked class has that subject at the same hour and its group students leave to the group lesson. A class without the link is **fora da ligação**. |
| **Atividade fora da escola** | Outside activity | Rule type that places a class, a teacher and optionally a subject at a place (**Local**) on chosen days and hours. The place is a building with rooms, and travel time applies. |
| **Disciplina só em certas horas** | Subject window | Rule type that keeps a subject inside some hours on chosen weekdays and dates. Periods outside the window have no lessons of the subject. |
| **Falta de vários dias** | Absence of several days | One registration for all the lessons of a teacher between two days, with a suggested substitute for each one. It saves everything or nothing. |
| **Mudança à mão** | Edit by hand | A move, creation or removal of one published lesson by the direction, or the undo of one, without a new generation. The list **Mudanças feitas à mão** shows the last ones of the published timetable. |
| **Horas por colocar** | Hours to place | Hours of the plan that no published lesson holds. Removing a lesson adds to them, and creating one uses them. |
| **Salas livres** | Free rooms | Public page behind its own secret link, off by default. It shows the free hours of each room on a day, and never who uses it. |
| **Publicar por períodos** | Publish by periods | School switch in `/config?tab=publication`, off by default. When on, teachers, students, and public links see only up to the last published day, and regeneration protects those weeks. |
| **Último dia publicado** | Last published day | Inclusive cutoff date (`published_until`) up to which published schedules are visible and protected when **Publicar por períodos** is enabled. |
| **Exportar** | Export page | Admin page (`/exports`) to download class/teacher timetable PDFs or ZIP bundles, view export history, and (when enabled) prepare eSchooling passes. |
| **Passagem para o eSchooling** | eSchooling pass | Recorded snapshot (`schedule_export`, kind `ESCHOOLING`) saved when the administrator clicks **Marcar como passado**, used to show what changed since the previous pass. |

## Technical Terms and Abbreviations

| Abbreviation / Term | Full Name | Definition |
| :--- | :--- | :--- |
| **API** | Application Programming Interface | RESTful HTTP interface provided by the backend service. |
| **Beat** | Celery beat scheduler | Process that publishes periodic Celery tasks. |
| **CP-SAT** | Constraint Programming - Satisfiability | Optimization solver engine from Google OR-Tools used for schedule generation. |
| **JWT** | JSON Web Token | Signed authentication token generated by Clerk and verified by the backend. |
| **Nginx** | Web server | Serves the compiled frontend and proxies `/api/` requests to the backend. |
| **Occurrence** | Operational occurrence | Record that explains a scheduled block outcome, such as a gap or substitution. |
| **RBAC** | Role-Based Access Control | Capability checks based on active membership flags (`admin`, `teacher`). |
| **Recovery link** | Recovery relation | Link from an adaptive repair block to the original published block. |
| **RLS** | Row-Level Security | PostgreSQL feature that enforces tenant isolation per row. |
| **STE** | Simplified Technical English | Controlled writing standard (ASD-STE100) used for documentation clarity. |
| **Foundation status** | Organization setup state | `NOT_STARTED`, `IN_PROGRESS`, or `COMPLETED`; it controls the normal authenticated route gate. |
| **Readiness depth** | Operational readiness level | Cumulative level from 0 to 6 that measures whether the bases for schedule generation exist. |
| **Prevalidation** | Generation preflight | Pure check that returns blockers, warnings, and a fingerprint before a generation request. |
| **Draft version** | Optimistic concurrency version | Monotonic version sent as `expected_version` to prevent overwriting another administrator's draft. |
| **Current member** | Local organization member | The tenant-scoped membership returned by `/members/me` and used by route guards. |
| **Tutorial run** | Local tutorial execution | Browser-scoped tutorial state identified by a run ID and separated from operational data. |
| **Tutorial checkpoint** | Local tutorial progress | Minimal browser-only state with a 30-day expiry; it is not an operational record. |
| **Preparation dashboard** | Pre-operational dashboard | Dashboard mode shown after Foundation and before the first real schedule approval. |
| **Operational dashboard** | Active operations dashboard | Dashboard mode shown after the first real schedule approval. |

## Related Documents

- [Director Onboarding](ONBOARDING.md)
- [Project Overview](PROJECT_OVERVIEW.md)
- [Professional Education Domain](../02_domain_model/PROFESSIONAL_EDUCATION.md)
