---
name: cronos-frontend
description: Cronos frontend and visual design skill. Use for React 19 pages, routes and guards, TanStack Query data hooks, Clerk UI flows, forms, components, CSS, design tokens, UI copy, the tutorial, the marketing site, and frontend tests, and when asked to "deslop" a screen.
---

# Cronos Frontend

When you add or change a screen, read the [UI Rules](ui-rules.md) and the [Design System](../../../documentation/06_frontend_ux/DESIGN_SYSTEM.md) first, and look at a comparable screen.

## Start here

- Routes: `frontend/src/App.jsx`. Guards: `frontend/src/routeGuards.jsx` (`RequireAdmin`, `RequireTeacher`, `MemberGate`). Role helpers: `frontend/src/roleAccess.js`.
- Navigation: `frontend/src/components/appNavigation.js`.
- Data hooks: `frontend/src/features/<area>/data.js`. Query keys and invalidation: `frontend/src/features/queryKeys.js`.
- API client: `useApiClient()` from `frontend/src/ApiClientContext.jsx` attaches the organization-scoped Clerk token.
- Error messages: `frontend/src/utils/apiErrors.js` (`getApiErrorMessage`) and the [Feedback Message Matrix](../../../documentation/06_frontend_ux/FEEDBACK_MESSAGE_MATRIX.md).
- Tokens: `frontend/src/styles/brand.tokens.css`. Application styles: `frontend/src/index.css` and `frontend/src/styles/`. Marketing styles: `frontend/src/features/marketing/styles/` and `frontend/src/pages/MarketingSite.css`.

## Reference implementation

Copy Rooms for a new list-and-form feature:
`frontend/src/pages/Rooms.jsx` + `frontend/src/components/Forms/RoomForm.jsx` + the `useRooms`, `useCreateRoom`, `useUpdateRoom`, and `useDeleteRoom` hooks in `frontend/src/features/catalog/data.js` + `frontend/src/test/RoomForm.test.jsx`.
Drop the tutorial props (`allowedActions`, `readOnly`, `data-tutorial-target`) unless the tutorial uses the page.

## Copy and actions

- Use PT-PT, sentence case, and the shared labels of `frontend/src/utils/terminology.js`. Follow the [copy contract](../../../documentation/06_frontend_ux/FRONTEND_ARCHITECTURE.md#contracts-and-invariants).
- Opening a form, creating, saving edits, and applying a local draft are different actions. So are removing, archiving, and restoring.
- Use "Cancelar" for unsaved edits and "Fechar" for consultation or a clean availability editor.
- Name the action in confirmations and busy states. Promise only what the code guarantees.
- Translate technical terms in the presentation layer. Keep API and CSV field names, error codes, and validation rules.
- Update tooltips, accessible names, tutorial instructions, and test selectors with the visible copy.

## Style

- Use the existing tokens, components, control sizes, and spacing. Do not hard-code a color or add a CSS framework.
- Fix the shared component or token, after a search of its callers, instead of a page override.
- One compact `PageHeader` per page. Cancel comes before save, at the lower right of a form.
- Marketing styles stay under the `.cronos-marketing` root and the `cronos-*` classes.

## Minimal proof

- `node scripts/test.mjs fast --compact --scope frontend -- <test file>` during TDD.
- `npm run verify:checks` in `frontend/` before the pull request.
- `node scripts/test.mjs e2e --project <name> --compact -- -g <test title>` for a changed journey.
- For marketing pages, also `npm run build` and `npm run test:marketing-assets`: they are pre-rendered.

## Boundaries

- Pages and components never call `apiClient` or `fetch` directly. ESLint and architecture tests enforce this; use a `data.js` hook.
- The client guard is UX only. The backend enforces permissions.
- Every query key is organization-scoped through `orgQueryKey`.

## Pitfalls

- Mutations list the query roots that they invalidate by hand. A new query key joins every related list.
- The tutorial reuses real pages and mocks the API in `frontend/src/features/tutorial/tutorialApiAdapter.js`. New endpoints of tutorial pages need adapter entries.
- A new public page goes into `frontend/src/App.jsx`, and into `renderPublicRoute.jsx`, `content/metadata.js`, and `content/navigation.js` of `frontend/src/features/marketing/`.
- The contact form uses native `fetch` in `frontend/src/features/contact/data.js`, not `apiClient`.
- Read only the section that you need of `SchoolConfigSections.jsx`, `Occurrences.jsx`, and `index.css`.
- Page tests that mock the data hooks cannot see a wrong endpoint. Cover new hooks in `frontend/src/test/featureDataHooks.test.jsx` or with MSW in the `dom-network` project.
- Run Vitest in a worktree with a real `node_modules` folder, not a Windows junction.

## Done when

- The proof above passed, and the changed screens follow every section of the UI Rules in the real browser.
- [Routes and Permissions](../../../documentation/06_frontend_ux/ROUTES_AND_PERMISSIONS.md), [Frontend Architecture](../../../documentation/06_frontend_ux/FRONTEND_ARCHITECTURE.md), [Accessibility](../../../documentation/06_frontend_ux/ACCESSIBILITY.md), and the Design System show any new route, ownership, or pattern.
