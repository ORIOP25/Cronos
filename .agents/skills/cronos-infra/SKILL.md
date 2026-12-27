---
name: cronos-infra
description: Cronos infrastructure and release skill. Use for Docker and Compose, the test runner, GitHub Actions CI, pull request delivery, Railway, Cloudflare Pages and DNS, Clerk dashboard configuration, Hostinger mail, Resend, deploy verification, and production diagnosis.
---

# Cronos Infra

Load `cronos-base` and `ponytail` first.

## Start here

- Commands: [Command Reference](../../../documentation/00_getting_started/COMMAND_REFERENCE.md).
- Providers and production: [Cloud Operations](../../../documentation/09_ops_observability/CLOUD_OPERATIONS.md).
- Deployment contract and secrets: [Deployment Runbook](../../../documentation/09_ops_observability/DEPLOYMENT_RUNBOOK.md).
- CI: `.github/workflows/ci.yml`, `.github/workflows/nightly.yml`, `.github/workflows/deploy-check.yml`, and [Testing and CI](../../../documentation/08_security_quality/TESTING_AND_CI.md).
- Test plan: `scripts/test-plan.mjs` with tests in `scripts/test-plan.test.mjs`. Minutes: `node scripts/ci-minutes.mjs`.
- Runner: `scripts/test.mjs` with tests in `scripts/test.test.mjs`.

## Delivery loop

1. Finish what only you can judge: the review findings are closed, the local broad proofs passed, and the branch contains the current `origin/main`.
2. Run this once, in the background:

   ```powershell
   node scripts/deliver-pr.mjs --worktree <path> --branch <name> --title "<title>" --body-file <path>
   ```

   It pushes, opens or reuses the pull request, waits for CI, squash-merges exactly the commit that CI verified, and waits for the `Deploy check` of the merge commit.
   It prints `DELIVERED | ...` or `STOPPED | <reason>` with the last lines of a failed job. GitHub also refuses a direct or red push to `main`, for administrators too. Do not merge around a stop.
3. After a stop, fix the cause and run the same command again, with the worktree on the same branch. It continues from the state on GitHub, also after the merge.
   After the first push, bring `main` in with `git merge origin/main`. A rebase would rewrite published history.
   When it stops on the protected core, show the owner in plain Portuguese what changes. Add `--owner-approval "<their words>"` only after a yes in the conversation.
   For a SonarCloud failure, read the finding. Add `--accept-sonar` only when it is not a bug, vulnerability, or hotspot, and note it in the pull request.
4. A check that the plan skips is not a failure; the `plan` job summary says why.
5. Immediately after squash-merge, clean up temporary state: verify any temporary worktree is clean and merged, remove it (`git worktree remove <path>`), delete merged local branches (`git branch -d <branch>`), and run `git worktree prune` and `node scripts/test.mjs clean`. Leave 0 temporary worktrees, 0 merged branches, and 0 orphan warm containers or networks; never touch the local `cronos` stack or its volumes.
6. The next morning, check `gh run list --workflow Nightly --limit 1`. A red run makes every pull request run its complete plan: fix it first.

## Boundaries

- Read-only provider inspection needs no approval. Every provider write needs explicit owner approval.
- Never print secret values. `railway variable list --json` prints raw values; list names only.
- Never use live Clerk keys in tests. E2E needs `pk_test_` and `sk_test_` keys and `+clerk_test@example.com` emails.
- Never run `docker compose down -v` or prune volumes.
- Never weaken a CI gate, skip a test, or add retries to make CI pass.
- Preserve the Hostinger MX, SPF, and DKIM records and the Resend `forms` records in any DNS change.

## Pitfalls

- A branch without a pull request gets no automatic CI.
- `e2e-browser` is skipped for Dependabot and fork pull requests; that skip is not proof. The `Nightly` run covers it after the merge.
- A draft pull request runs no CI job. Mark it ready for review to run the plan.
- Weekly the owner gets the `node scripts/ci-minutes.mjs` numbers: minutes used, forecast, and merged pull requests.
- On Windows, filtered backend runs reuse `cronos-test-warm-*`, and local `e2e --warm` reuses `cronos-e2e-warm-*` (local-only, never CI). Run `node scripts/test.mjs clean` to remove idle or orphan warm containers and networks without touching the local `cronos` stack or its volumes. See the [warm test stack](../../../documentation/00_getting_started/COMMAND_REFERENCE.md#warm-test-stack).
- Pass `--compact` to `node scripts/test.mjs` for concise terminal output while full raw logs stay under `.test-artifacts/`. Keep `git config core.fsmonitor false` inside Windows worktrees.
- `e2e-browser` uses the real Clerk development instance and shared test identities. If a provider test fails with a Clerk FAPI error (for example an HTML body instead of JSON) on a change that cannot affect it, rerun the failed job once with `gh run rerun <run-id> --failed`. Investigate if it fails again.
- SonarCloud is not a required check. Follow the Sonar rule in [AGENTS.md](../../../AGENTS.md#git-ci-and-delivery).
- Every merge to `main` redeploys the API, worker, and supervisor, including frontend-only and documentation merges.
- Railway does not read `backend/railway/*.json`; they are the reference for the service settings. See the [Deployment Runbook](../../../documentation/09_ops_observability/DEPLOYMENT_RUNBOOK.md#railway-service-settings).
- On Windows, the runner runs Python inside `cronos-backend-test:local`. Rebuild it with `node scripts/test.mjs setup --scope backend` after dependency changes.
- Changes to `scripts/test.mjs` need `npm run test:scripts` in `frontend/`.

## Done when

- CI is green on the pull request, the merge is done, and the Deploy check passed for the merge commit.
- Any provider state you relied on is reported with the date you observed it.
