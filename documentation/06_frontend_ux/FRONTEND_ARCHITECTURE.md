# Frontend Architecture

## Purpose

This document describes the React SPA, route composition, client state, authentication, and API transport.

## Intended Reader

This document targets React engineers and UI maintainers.

## Prerequisites

Read [Routes and Permissions](ROUTES_AND_PERMISSIONS.md) and [Design System](DESIGN_SYSTEM.md).

## What the System Does

The frontend uses React 19, Vite 8, React Router, Clerk, Axios, and TanStack React Query.
One Vite entry point serves the public marketing routes and authenticated application.

## Why the Behavior Exists

Lazy route loading keeps the initial bundle small.
`frontend/vite.config.js` puts the shared libraries in a `vendor` chunk, so a deploy that changes only the application leaves them in the browser cache.
`_worker.js` sends a `Link: rel=preconnect` header with the application shell, so the connections to the API and to Clerk open before the JavaScript runs.
React Query manages server state while component state handles form and view state.

## Components and Ownership

| Area | Implementation |
| :--- | :--- |
| Entry and providers | `frontend/src/main.jsx`, `UserQueryProvider.jsx` |
| Routes | `frontend/src/App.jsx` |
| Auth guards | `frontend/src/routeGuards.jsx`, `roleAccess.js` |
| API transport | `frontend/src/apiClient.js` |
| Server state | `frontend/src/queryClient.js`, `frontend/src/features/*/data.js` |
| Progression data | `frontend/src/features/progression/data.js` (`useProgression`, `orgQueryKey('progression', orgId)`); deadline authorization hooks live in `frontend/src/features/scheduling/data.js` and invalidate it on grant or revocation |
| Feature directories | `frontend/src/features/` |
| Authenticated layout | `frontend/src/components/DefaultLayout.jsx` |
| Global transient feedback | `frontend/src/components/AppToaster.jsx` |
| Shared application states | `frontend/src/components/FeedbackBanner.jsx`, `StatePanel.jsx` |
| Guided forms | `frontend/src/components/GuidedFormShell.jsx`, `GuidedFormProgress.jsx` |
| Marketing layout | `frontend/src/features/marketing/components/layout/MarketingLayout.jsx` |
| Marketing content | `frontend/src/features/marketing/` and `frontend/src/pages/marketing/` |
| Marketing metadata | `frontend/src/features/marketing/content/metadata.js` |

## Data or Request Flow

1. `main.jsx` mounts `ClerkProvider`, `ErrorBoundary`, `UserQueryProvider`, and one `AppToaster`. `UserQueryProvider` replaces the query cache only when the user changes, not when Clerk finishes loading for a visitor.
2. `App.jsx` selects public, signed-in, admin, or teacher routes.
3. Clerk provides an organization-scoped token getter.
4. `apiClient` attaches the token to authenticated Axios requests.
5. Feature hooks read or mutate API data through React Query.
6. Pages and components emit short results with `react-hot-toast` after an attempt.
7. Public contact uses `fetch` and does not use the Clerk interceptor.

## Contracts and Invariants

- Application copy uses PT-PT and sentence case. Reuse common action labels from [terminology.js](../../frontend/src/utils/terminology.js).
- Opening a creation form, creating a record and saving an edit have distinct labels. Removal, archival and restoration keep distinct meanings and warnings.
- Availability editors use Cancelar while changes remain unsaved and Fechar when no changes remain. Closing preserves successful saves after a partial failure.
- Action failure messages use "Não foi possível" and name the action. Preserve specific recovery guidance and API-error classification.
- Busy labels name the action in progress and use a single ellipsis character. Keep singular and plural consistent across actions, confirmations and results.
- Use aula conjunta consistently. Reserve Furo for operational states and counts; use tempos livres or tempo máximo sem aulas for scheduling gaps and presence rules.
- Update visible copy, tooltips, accessible names and tutorial instructions together. Check affected browser selectors, including helpers shared by creation and editing.
- Reuse the [Design System](DESIGN_SYSTEM.md) for action variants, icons, dimensions and layout. Do not introduce a new presentation for equivalent behavior.

- `VITE_API_BASE_URL` defaults to `/api/v1`.
- Class header edits use the course-scoped mutation in [catalog data hooks](../../frontend/src/features/catalog/data.js).
- Mutations do not retry.
- Queries retry at most twice for network, `408`, `429`, and `5xx` errors.
- Queries keep data fresh for 30 s by default ([queryClient.js](../../frontend/src/queryClient.js)). Session, legal and foundation gate queries keep `staleTime: 0`; the current member keeps 60 s. Semi-static catalog, school configuration and roles reads keep 5 min without refetch on window focus. Mutations that change those views invalidate `heatmap`, `classes`, `class-subjects` or `courses` as applicable.
- Heavy and ephemeral feature queries set a shorter `gcTime` from [queryKeys.js](../../frontend/src/features/queryKeys.js). The global `gcTime` default stays 5 min.
- Organization change removes the previous organization's queries except the shared public roots (`removeOrgQueries` in [queryKeys.js](../../frontend/src/features/queryKeys.js)). `App.jsx` calls it alongside storage and toast cleanup.
- `DraftPanel` mounts its diff child only while "Ver alterações" is open, so closing releases the diff query after the ephemeral interval.
- Import mutations keep `gcTime: 0` ([imports data hooks](../../frontend/src/features/imports/data.js)). File variables and validation results release when the hook unmounts.
- The teacher schedule horizon polls every 30 s only while the window is active ([scheduling data hooks](../../frontend/src/features/scheduling/data.js)).
- Foundation draft autosave reconciles `foundation-status` only while the cached status is absent or `NOT_STARTED`. Completion still invalidates every dependent cache ([foundationData.js](../../frontend/src/features/foundation/foundationData.js)).
- Teacher routes require a teacher capability and linked profile.
- Pages and components must not import TanStack hooks or `apiClient` directly.
  They compose feature data hooks. The ESLint configuration enforces this rule.
- Feature data hooks live in the feature directories, for example `frontend/src/features/*/data.js`.
- One `AppToaster` instance owns durations, position, and theming for transient feedback.
- Success and information toasts last 4000 ms. Transient error toasts last 6000 ms.
- The toast position is `top-right` from 768 px and `top-center` below that width.
- `App.jsx` removes visible toasts when the user or organization changes.
- `hooks/useAttemptScope.js` guards async results with the identity that started them.
- A stale result emits no feedback and changes no draft.
- Field validation stays next to the field or group. Validation never uses a toast.
- The [Feedback Message Matrix](FEEDBACK_MESSAGE_MATRIX.md) records the channel and owner per operation.
- Toasts carry short Portuguese text. Errors use `role="alert"`; other toasts use `role="status"`. A toast never holds a required action.
- Field errors use `aria-invalid` and `aria-describedby`, keep existing descriptions, and focus the first invalid field after a failed submit.
- Classify API errors with `getApiErrorCode` and `getApiErrorPresentation`, never by searching message text.
- Failures of polling or autosave stay in a readable state near the indicator, not in a toast sequence.
- Marketing styles use the `cronos-*` namespace.
- `metadata.js` is the single source for public route metadata.
- The build emits one HTML file for each route in `metadata.js`, plus `404.html`.
- Marketing pages render on the client and as build-time static HTML.
- Nginx serves pre-rendered marketing pages with `try_files $uri $uri.html =404`.
- Nginx serves application routes from `app-shell.html`.
- The tutorial uses `TUTORIAL_VERSION` 3 and a 13-step guide.

## States and Transitions

Bulk removal lets administrators select visible courses, classes, subjects, rooms, or eligible members.
It asks for one confirmation, then calls the existing removal action for each selected record.
The operation reports individual failures and keeps those records selected. Successful removals do not roll back.
Room confirmations include the effects on fixed-room assignments. Changing organization clears the selection and feedback.
`BulkRemoval.jsx` owns the shared selection controls, contextual actions, confirmation list and collapsible failure details. The select-all control stays available in the mobile table layout. `useBulkRemoval` keeps removal state and execution separate from presentation.

Disciplinas can change the block settings of several selected subjects in one request (`PATCH /subjects/block-settings`); the search and mark filters limit what "Selecionar todos" selects. Removing the technological mark keeps the block limits.

Route guards move through loading, signed-out, organization selection, member error, or authorized states.
Contact submission moves through questionnaire steps, pending, error, and success states.
Foundation moves through ten validated steps, draft persistence, conflict, and completion states.
Availability keeps persisted server data separate from a local paint draft (`useAvailabilityDraft`). The grids use the school marks: Aulas, Adicionais, Cargos (teachers only) and em branco (a cell with no stored row). A resource with no proposal (`submitted` false) shows "Sem proposta: disponível a qualquer hora", and saving the grid submits it. The teacher grid also holds the "Alterna de 15 em 15 dias" switch with its start date and the Semana 1 and Semana 2 tabs, plus an Almoço start per day that only applies while the school lunch rule is on. The lunch rule comes from the teacher availability read itself, not from the administrator-only grid settings route, so `/my-availability` works for teachers. An empty alternation start marks the date field invalid with a visible hint and blocks saving; switching alternation off clears unsaved week 2 edits. Each day header has a Dia completo button that paints Aulas on that day in the current grid and week. `AvailabilityWorkspace` composes these parts for `MyAvailability` and the editor modals. Teachers save one body `{alternation_start, slots, lunch}`; classes save `{slots}`.
The member editor opens administrative availability with the member's teacher identifier and preserves its profile draft on return.
Successful access actions update the editor's optimistic version without discarding edited fields. Removal closes the editor.
Occurrence links include their school date. Availability queries keep each date's grid in a separate cache entry.
Unknown teacher links show an explicit error instead of an unidentified grid.
Course creation includes a filled initial class draft. Incomplete edited drafts block submission and retain their values.
Import downloads show preparation on the selected model and success or failure through a visible toast.
Import validation results belong to the file selection and attempt scope that started them. Changes to files discard older responses.
Lesson log and approval mutations invalidate the active organization's dashboard, week, and approval queries.
Mobile debt cards show the class, subject, teacher, gaps, and duration without a wide table.
Dashboard debt values use the same duration formatter and debt tab as the occurrence page.
Published schedule conflicts require attention. An expandable schedule health list identifies affected blocks and links to each teacher week.
Class progress keeps its existing filters and starts with a compact preview. The expansion control exposes the full filtered list.
Teacher progress starts with collapsed class disclosures. Class module details open automatically while editing progress.
Proposal priority analysis is optional disclosure content. Generation warnings and approval actions stay outside that disclosure.
Long lists reveal rows in steps through [useShowMore.js](../../frontend/src/hooks/useShowMore.js), with a "Mostrar mais" button and a contextual accessible name. `DraftPanel` applies it to diff changes, class-time groups, other causes, exceptions and rule shortfalls. `SchoolPlanImport` change detail applies it to change rows. Partial-proposal totals and authorize-all still read the full arrays.
Closed disclosures use [ProgressiveDetails.jsx](../../frontend/src/components/ProgressiveDetails.jsx). The body mounts on first open and stays mounted hidden after closing. A forced open state renders the body immediately while editing. Progression mobile class cards, `ClassDetails` subject cards, `MyProgress` class cards, `SchoolPlanImport` change detail and `DraftPanel` (exception and rule lists and priority analysis) use it.
Generation job polling keeps the last known job state and retries a transient poll failure on the fixed interval. The indicator shows the inline error meanwhile. Polling stops on a terminal status or a permanent client error. See [scheduling data hooks](../../frontend/src/features/scheduling/data.js).
Rejecting a draft refreshes the active organization's status, current-draft, diff, and preparation caches without invalidating the published `weekSchedule`. Another organization's caches stay untouched, and the pending-draft prevalidation warning clears once the preparation query refetches.
The Horários grid can preview the pending proposal in read-only mode. The "Horário publicado / Proposta pendente" toggle appears only when the proposal is not stale and the user can generate. The preview adds `proposal_id` to the week query and disables lesson logging. The mode is held in memory, so approval or rejection returns the grid to the published week.
The Horários page can move one published lesson by hand. The lesson modal offers "Mover aula" to the direction for a future pending lesson without occurrence; the move screen replaces the page, shows each place of the week with its room, notices or refusal reasons, lets the week change, and sends the chosen place to `/lesson-edits/move`. It starts on the first day with a possible place, keeps one day column below 768 px, and returns focus to the timetable on closing.
In the class view of the published timetable the direction can also create a lesson in a future empty grid hour. The "Criar aula" button opens a dialog listing the subjects with hours left, their teacher, room, notices and partial credit, and the subjects that cannot take the hour with the reason; the chosen subject is sent to `/lesson-edits/create`. The same dialog of a future pending lesson offers "Remover aula" with an inline confirmation and sends the shown lesson to `/lesson-edits/remove`; a short day adds its notice. Below the timetable, "Mudanças feitas à mão" opens on demand, lists the last edits with who and when, and undoes the last edit of a lesson through `/lesson-edits/{id}/undo`; it is hidden in the tutorial and in read-only views.

## Failure Modes

- Missing Clerk configuration blocks authenticated startup.
- A `401` member request offers organization-session recovery.
- A `403` member request displays an access message.
- API errors use normalized messages from `frontend/src/utils/apiErrors.js`.
- Shared state panels render loading, error, and empty states.
- Persistent warnings and business blocks use `FeedbackBanner` near the affected content.
- Business blocks stay in context. Transient recoverable failures use toasts.

## Verification Procedure

1. Run `npm ci` inside `frontend/`.
2. Run `npm run audit:production`.
3. Run `npm run verify`.
4. Run the complete verification command before integration.

## Source Map

- `frontend/src/main.jsx`
- `frontend/src/App.jsx`
- `frontend/src/components/AppToaster.jsx`
- `frontend/src/hooks/useAttemptScope.js`
- `frontend/src/apiClient.js`
- `frontend/src/queryClient.js`
- `frontend/src/styles/brand.tokens.css`
- `frontend/src/styles/app-shell.css`
- `frontend/src/routeGuards.jsx`
- `frontend/Dockerfile`
- `frontend/nginx.conf` (production)
- `frontend/nginx.ci.conf` (CI and the Dockerfile `local` target)

## Onboarding Frontend Architecture

The onboarding path is split into independent features:

- `routeGuards.jsx` waits for Clerk, the active organization, and `/members/me` before routing.
- For an incomplete organization, `/members/me` exposes `can_manage_foundation` after the backend verifies the active administrator against Clerk's organization creator.
  Completed organizations route by member role without another creator lookup.
- `useOnboardingCompletion.js` waits for the Clerk organization, bootstraps the local member, and completes legal acceptance without an intermediate route.
- `FoundationWizard.jsx` owns the ten-step interaction, autosave queue, version conflict state, and completion navigation.
- `foundationModel.js` contains pure step and validation rules.
- `foundationData.js` owns React Query keys and invalidation.
- `features/tutorial/` owns local scenario state, reducer transitions, normalization, expiring storage, and the API boundary.
  It renders a 13-step guide under `TUTORIAL_VERSION` 3 and uses a mock Axios adapter.

Foundation completion invalidates `foundation-status`, `foundation-draft`, `current-member`, dashboard, and readiness queries as one mutation lifecycle.
The real dashboard passes `autoStartGuide={false}` so the post-completion destination is stable.
The tutorial can still be opened explicitly from the dashboard or `/guide`.

## Related Documents

- [Feedback Message Matrix](FEEDBACK_MESSAGE_MATRIX.md)
- [Routes and Permissions](ROUTES_AND_PERMISSIONS.md)
- [Design System](DESIGN_SYSTEM.md)
- [Accessibility](ACCESSIBILITY.md)
