# Routes and Permissions

## Purpose
This document specifies application client routes, accessibility controls, and role-based route protection guards.

## Intended Reader
This document targets frontend developers maintaining routes and navigation.

## Prerequisites
Read [Members and Access](../02_domain_model/MEMBERS_AND_ACCESS.md).

## Client Routes Table

| Route Path | Page Component | Access Level | Description |
| :--- | :--- | :--- | :--- |
| `/` | `pages/marketing/HomePage.jsx` | Public | Public landing page for signed-out users |
| `/vantagens` | `pages/marketing/VantagensPage.jsx` | Public | Marketing comparison and benefits |
| `/como-funciona` | `pages/marketing/HowItWorksPage.jsx` | Public | Marketing workflow explanation |
| `/sobre`, `/about` | `pages/marketing/AboutPage.jsx` | Public | Cronos story and founder information |
| `/ajuda` | `pages/marketing/HelpPage.jsx` | Public | Frequently asked questions |
| `/contacto`, `/contact` | `pages/marketing/ContactPage.jsx` | Public | Demonstration request questionnaire |
| `/privacidade`, `/privacy` | `features/legal/LegalDocumentLayout.jsx` | Public (also when signed in) | Privacy policy document |
| `/termos` | `features/legal/LegalDocumentLayout.jsx` | Public | Terms of service document |
| `/dpa` | `features/legal/LegalDocumentLayout.jsx` | Public | Data processing agreement |
| `/cookies` | `features/legal/LegalDocumentLayout.jsx` | Public | Cookies and local storage document |
| `/login/*` | `SignInPage.jsx` | Public | Authentication sign-in view |
| `/register/*` | `SignUpPage.jsx` | Public | Registration view |
| `/recuperar-palavra-passe` | `ForgotPasswordPage.jsx` | Public | Password recovery view |
| `/sign-in/*`, `/sign-up/*` | Redirect | Public | Redirect to `/login` or `/register` |
| `/horario/:token` | `PublicTimetable.jsx` | Public (also when signed in) | Read-only class timetable behind a school's secret link; `noindex`. See the [Tech Spec — Horário público das turmas](../02_domain_model/PUBLIC_CLASS_TIMETABLE_TECH_SPEC.md) |
| `/salas-livres/:token` | `FreeRooms.jsx` | Public (also when signed in) | Read-only free rooms of each day behind a school's secret link; `noindex` |
| `/foundation/waiting` | `FoundationWaiting.jsx` | Signed in | Waiting view for members who cannot manage the foundation |
| `/foundation` | `Foundation.jsx` | Foundation founder | Organization setup wizard |
| `/guide` | `Guide.jsx` | Admin | Optional tutorial guide |
| `/dashboard` | `Dashboard.jsx` | Admin | Administrative command center |
| `/schedules` | `Schedules.jsx` | Admin | Timetable view by class, teacher or room, read-only proposal preview, and generation trigger; the teacher view also shows roles and meetings of the week; the room view lists separate cards for a shared room and is not shown to teachers without admin. The class view moves, creates and removes published lessons by hand, and shows **Mudanças feitas à mão** and deadline authorizations |
| `/progression` | `Progression.jsx` | Admin | Per-class risk and pace, expandable subject and module hours, per-teacher pace, and deadline authorization grant or revocation; "Progressão" in the admin navigation after "Horários" |
| `/exports` | `Exports.jsx` | Admin | **Exportar**: download class/teacher timetable PDFs or a ZIP with one PDF per class/teacher, view export history (`schedule_export`), and (when enabled in `/config?tab=eschooling`) prepare eSchooling passes, fill missing codes inline, review changes, and mark periods as passed |
| `/courses` | `Courses.jsx` | Admin | Course catalog management |
| `/courses/:id` | `CourseDetails.jsx` | Admin | Course details, course director and classes list |
| `/courses/:courseId/classes/:classId` | `ClassDetails.jsx` | Admin | Class details view, class director and, with two or more buildings, the building and the days in another building |
| `/courses/:courseId/classes/:classId/subjects` | `ClassSubjects.jsx` | Admin | Class subject assignments, selected modules, and the own teacher, hours and order of each module (`features/catalog/ModuleValuesEditor.jsx`) |
| `/subjects` | `Subjects.jsx` | Admin | Subject catalog management |
| `/members` | `Members.jsx` | Admin | Team member management (`Equipa`), with the roles of each teacher |
| `/rooms` | `Rooms.jsx` | Admin | Room catalog management |
| `/absences` | `Occurrences.jsx` | Admin | Occurrence and substitution management |
| `/lesson-approvals` | `LessonApprovals.jsx` | Admin | Approve or reject lessons that teachers sent, one at a time or all of one teacher |
| `/my-schedules` | `MySchedules.jsx` | Teacher | Personal schedule and lesson logs, with roles, meetings and, with two or more buildings, the building of each lesson; the teacher sends each lesson for approval |
| `/my-availability` | `MyAvailability.jsx` | Teacher | Teacher availability grid with school marks, alternation and lunch |
| `/my-progress` | `MyProgress.jsx` | Teacher | Teacher assigned class progress |
| `/config` | `SchoolConfig.jsx` | Admin | Post-Foundation settings surface with tabs `settings` (**Período letivo**), `calendar` (**Calendário e interrupções**), `grid` (**Grelha horária**, with buildings, grid changes and travel time), `class-hours` (**Horas das turmas**), `room-types` (**Tipos de sala**), `roles` (**Cargos e reuniões**), `priorities` (**Prioridades do horário**), `lesson-switches` (**Sumários e aprovação**), `publication` (**Publicar por períodos**), `eschooling` (**eSchooling**), `public-timetable` (**Horário público**) and `free-rooms` (**Salas livres**); default tab `settings` |
| `/school-rules` | `SchoolRules.jsx` | Admin | **Regras**: the dated school rules as sentences, with filters and **Histórico** for ended rules; create, edit, copy, confirm, turn on or off and delete. Before saving, the form shows the published lessons against a rule (none for room rules or room exceptions, fixed lessons or activities, a role margin, a block exception, or the two class order preferences) and, for proportional teacher hours, the weeks with fewer school days; saving changes no lesson (`features/schoolRules/`). The **Grupos** tab (`?tab=grupos`) creates, edits and deletes student groups (`features/studentGroups/`) |
| `/imports` | `BulkImport.jsx` | Admin | Three-step page with one drop area (the third step, hours given before Cronos, has no bundle; its preview lists the value before and after of each changed module); additive CSV validation and atomic commit. One `.xlsx` (up to 5 MiB) is the school plan workbook: the page sends it alone to `/imports/workbook/validate`, asks the pupils of new classes and the joint partners, and confirms through `/imports/workbook/commit` only when the last check matches the answers (`features/imports/SchoolPlanImport.jsx`). A workbook with the `PROPOSTAS` sheet imports availability proposals (`AvailabilityProposalImport.jsx`) |
| `*` | `NotFoundPage.jsx` | Public | Not found view (404) |

## Route Guard Logic
Routes use `<RequireAuth>`, `<RequireAdmin>`, `<RequireTeacher>`, `<RequireFoundationAdmin>`, and `<RequireGuide>`:
- `<RequireAuth>` requires a signed-in session with no pending Clerk task.
- A member without admin capability is redirected to its default route from administrative routes.
- A member needs the teacher capability and a linked `teacher_id` for teacher routes.
- A member with both capabilities uses the admin default route.
- `getDefaultRouteForMember` maps `default_mode` `admin` to `/dashboard`, `teacher` to `/my-availability`, and any other value to `/dashboard`.
- `MemberGate` checks the session, organization activation, legal gate, Foundation gate, and capability in that order.

## Contracts and Invariants
- `/courses` offers `Importar CSV` and `Novo Curso`. Assignment imports remain available through `/imports`.
- Signed-out users accessing protected routes are redirected to `/login`.
- A signed-in user without an active organization sees the organization selector.
- The authenticated layout also provides the native Clerk selector to create or switch schools.
- Creating a school opens `/foundation` when the active administrator matches Clerk's organization creator identity. Selecting or leaving a school uses the normal root route guard.
- The demonstration layout hides the selector and cannot change the real active school.
- A pending Clerk organization task uses `/login/tasks/choose-organization` for organization selection only.
- The route gate bootstraps the selected organization and completes current legal acceptance in the background; the destination follows the foundation rules below.
- Foundation completes once per organization.
  An incomplete Foundation sends its active administrator who created the Clerk organization to `/foundation`.
  Every other member waits at `/foundation/waiting`.
  Local `created_by_membership_id` values do not establish the founder.
- A completed Foundation never shows the wizard again.
  An administrator lands on the role default (`/dashboard`), and other members land on their role default route.
  A visit to `/foundation` redirects an administrator to `/config`, the school settings surface.
  A successful activation continues to `/dashboard`, including when the member cache refreshes before the activation mutation finishes. If the status refresh arrives first, the administrator sees a loader until the member cache reconciles instead of returning to the wizard. The pending mutation is scoped to the active organization.
- `/legal/aceitar` is not a client route.
- Signed-in root visits use `getMemberRoute`, which resolves the completed role default or the foundation landing route.
- Public metadata comes from `features/marketing/content/metadata.js`.

## Failure Modes
- Route Not Found: Accessing invalid path renders `NotFoundPage.jsx` (404 view).

## Verification Procedure
- Log in as a teacher-only user. Open `/config` and verify redirection to `/my-availability`.
- Switch from a personal organization into a completed school as an administrator. Verify the app opens `/dashboard`, not `/foundation`, and that `/foundation` also redirects to `/config`.
- Switch into an incomplete school as a non-founder member and verify `/foundation/waiting`.

## Source Map
- Route Guards: `frontend/src/routeGuards.jsx`
- App Router: `frontend/src/App.jsx`
- Role Access Definition: `frontend/src/roleAccess.js`

## Onboarding Route Contract

The guard order is significant:

1. wait for Clerk authentication;
2. wait for the active organization and membership list;
3. bootstrap or read the current local member;
4. send users without a tenant to the Clerk organization task or selector;
5. complete current legal acceptance in the background for administrators, or show a compact administrator-required state;
6. apply the Foundation gate;
7. apply admin or teacher capability checks.

| Route | Access while Foundation is incomplete | Access after Foundation completion |
| :--- | :--- | :--- |
| `/foundation/waiting` | Signed-in member who is not the foundation founder | Not required; redirects to the member's role default route. |
| `/foundation` | Foundation founder | Foundation founder and any other member; redirects an administrator to `/config` and other members to their role default route. |
| `/guide` | Administrator | Administrator; tutorial remains optional. |
| `/dashboard` | No; normal admin routes are gated | Active administrator. |
| `/my-availability` | No; teacher routes are gated | Active teacher with a linked teacher profile. |

Foundation status is read from the current member and server status.
Only the founder can use the wizard.
`can_manage_foundation` requires an incomplete Foundation, active admin access, and a Clerk user matching the organization's provider-verified `created_by` identity.
A later administrator invited by the founder never owns the wizard.
The backend enforces creator access on the draft and complete endpoints (`backend/app/api/deps.py`) before and after completion.
`/members/me` avoids the provider lookup after completion because no member can manage the one-time wizard then.
Do not implement a client-only bypass for the gate.

## Related Documents
- [Frontend Architecture](FRONTEND_ARCHITECTURE.md)
- [Members and Access](../02_domain_model/MEMBERS_AND_ACCESS.md)
