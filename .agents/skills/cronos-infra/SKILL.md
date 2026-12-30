---
name: cronos-infra
description: Cronos infrastructure skill. Use for Docker and Compose, the test runner, GitHub Actions CI, Railway, Cloudflare Pages and DNS, Clerk dashboard configuration, Hostinger mail, Resend, deploy verification, and production diagnosis.
---

# Cronos Infra

## Start here

- Commands: [Command Reference](../../../documentation/00_getting_started/COMMAND_REFERENCE.md).
- Providers and production: [Cloud Operations](../../../documentation/09_ops_observability/CLOUD_OPERATIONS.md).
- Deployment contract and secrets: [Deployment Runbook](../../../documentation/09_ops_observability/DEPLOYMENT_RUNBOOK.md).
- CI: `.github/workflows/ci.yml`, `.github/workflows/weekly.yml`, `.github/workflows/deploy-check.yml`, and [Testing and CI](../../../documentation/08_security_quality/TESTING_AND_CI.md).
- Test plan: `scripts/test-plan.mjs` with tests in `scripts/test-plan.test.mjs`. Minutes: `node scripts/ci-minutes.mjs`.
- Runner: `scripts/test.mjs` with tests in `scripts/test.test.mjs`.

## Boundaries

- `railway variable list --json` prints raw secret values; list names only.
- E2E needs `pk_test_` and `sk_test_` keys and `+clerk_test@example.com` emails.
- Do not add retries to make CI pass.
- Preserve the Hostinger MX, SPF, and DKIM records and the Resend `forms` records in any DNS change.

## Pitfalls

- A branch without a pull request gets no automatic CI.
- `e2e-browser` is skipped for Dependabot and fork pull requests; that skip is not proof. The `Weekly` run covers it after the merge.
- A draft pull request runs no CI job. Mark it ready for review to run the plan.
- After the first push, bring `main` in with `git merge origin/main`. A rebase would rewrite published history.
- On Windows, filtered backend runs reuse `cronos-test-warm-*`, and local `e2e --warm` reuses `cronos-e2e-warm-*` (local-only, never CI). Run `node scripts/test.mjs clean` to remove idle or orphan warm containers and networks without touching the local `cronos` stack or its volumes. See the [warm test stack](../../../documentation/00_getting_started/COMMAND_REFERENCE.md#warm-test-stack).
- Pass `--compact` to `node scripts/test.mjs` for concise terminal output while full raw logs stay under `.test-artifacts/`. Keep `git config core.fsmonitor false` inside Windows worktrees.
- `e2e-browser` uses the real Clerk development instance and shared test identities. If a provider test fails with a Clerk FAPI error (for example an HTML body instead of JSON) on a change that cannot affect it, rerun the failed job once with `gh run rerun <run-id> --failed`. Investigate if it fails again.
- The Clerk MCP server in `.mcp.json` manages applications, configuration, and users after the owner signs in once. It cannot create, rotate, or delete a secret key of an existing instance: that needs the API keys page of the Clerk dashboard.
- SonarCloud is not a required check. Its failure blocks a merge only for a bug, a vulnerability, or a security hotspot in the changed code. Otherwise deliver with `--accept-sonar` and note it in the pull request.
- A merge redeploys the API, worker, and supervisor only when it changes `backend/`. After another merge, they keep the previous revision.
- Railway does not read `backend/railway/*.json`; they are the reference for the service settings. See the [Deployment Runbook](../../../documentation/09_ops_observability/DEPLOYMENT_RUNBOOK.md#railway-service-settings).
- On Windows, the runner runs Python inside `cronos-backend-test:local`. Rebuild it with `node scripts/test.mjs setup --scope backend` after dependency changes.
- Changes to `scripts/test.mjs` need `npm run test:scripts` in `frontend/`.

## Done when

- The Deploy check passed for the merge commit.
- Any provider state that you relied on is reported with the date of the observation.
