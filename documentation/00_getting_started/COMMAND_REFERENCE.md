# Command Reference

## Purpose

This document is the single authority for how to set up, verify, run, and inspect Cronos.
Other documents and skills link here instead of copying commands.

## Intended Reader

This document targets AI agents and engineers who change or verify the repository.

## Prerequisites

- Node 24, npm 11, Docker 29, and Docker Compose 5.
- Python 3.14 on Linux and macOS. On Windows the runner executes Python inside the `cronos-backend-test:local` image.
- Run every command from the repository root unless a row names another directory.

## What the System Does

The root runner `scripts/test.mjs` owns test execution.
It resolves Python, npm, and Docker for the current platform.
It writes one run report per invocation under `.test-artifacts/`.
Direct `pytest` or `npm` calls skip these protections. Use them only where this document names them.

## Why the Behavior Exists

On Windows, `python` is often missing from `PATH` and a global `npm` can be incomplete.
The runner removes that ambiguity, isolates test databases, and records revision and timings.
One reference prevents agents from following stale procedures.

## Components and Ownership

### Command categories

| Category | Effect | Approval |
| :--- | :--- | :--- |
| Diagnosis | Reads versions and files only. | None. |
| Preparation | Installs locked dependencies or builds local images. | None. |
| Isolated tests | Start and remove their own Compose project `cronos-test-<token>`. | None. |
| Local maintenance | Changes the local development database or containers. | None, except `docker compose down`. |
| Production | Reads or changes cloud providers. | Read-only is free. Any write needs explicit user approval. |

### Runner commands

| Task | Command | Prerequisites | Effects | Proves |
| :--- | :--- | :--- | :--- | :--- |
| Check tools | `node scripts/test.mjs doctor --profile fast` | None | None | Node 24, npm 11, Python 3.14, and installed dependencies. |
| Check Docker and E2E inputs | `node scripts/test.mjs doctor --profile all` | None | None | Also Docker 29, Compose 5, and the E2E environment variables. |
| Prepare | `node scripts/test.mjs setup --scope all` | Docker on Windows | Builds `cronos-backend-test:local` on Windows, or creates `backend/.venv` elsewhere. Runs `npm ci --ignore-scripts --prefer-offline --no-audit --no-fund` and skips `playwright install chromium` when the matching binary already exists. | Locked dependencies install. |
| TDD loop | `node scripts/test.mjs fast --scope backend\|frontend\|all [-- args]` | `setup` | None | `backend/tests/unit/` with sockets disabled (`-n 4 --dist=worksteal` for multi-file or `-k` runs; `-n 0` on a single `tests/...` file unless `-n` is passed), and the Vitest `node`, `dom`, and `dom-network` projects. |
| Backend database tests | `node scripts/test.mjs integration [-- args]` | Docker | Starts a unique test stack on random loopback ports, then removes it. A filtered run on Windows reuses the [warm test stack](#warm-test-stack). | `backend/tests/integration/` with four workers, then `backend/tests/contracts/`. |
| Backend critical tests and coverage | `node scripts/test.mjs critical --scope backend` | Docker on Windows. Elsewhere, PostgreSQL and Redis at the URLs in `DATABASE_URL`, `MIGRATION_DATABASE_URL`, `TEST_DATABASE_URL`, and `REDIS_URL` | On Windows without those URLs, uses the [warm test stack](#warm-test-stack). Elsewhere, writes `.coverage.*` files in `backend/` | The `unit` and `db` groups of `backend/tests/critical_manifest.json` and their coverage thresholds. |
| Browser journeys | `node scripts/test.mjs e2e [--project <name>] [--warm]` | Clerk test keys and reserved test emails (see below); free port `5174` | Builds images, starts a full test stack on `127.0.0.1:5174`, prepares Clerk test state, then removes the stack. `--warm` (`--reuse-stack`) reuses a local warm stack when the app hash matches. | Playwright projects `public`, `auth`, `app`, `isolated`, `readonly`, `capacity`, `provider`. |
| Browser journeys of the local changes | `node scripts/test.mjs e2e --changed` | Same as `e2e` | Same as `e2e`; does nothing when the changes need no browser journey | The browser specs that the [test plan](../08_security_quality/TESTING_AND_CI.md#test-plan) selects for the changes since the branch point of `origin/main`, the same selection that CI runs. |
| Capacity smoke | `node scripts/test.mjs capacity-smoke` | Same as `e2e` | Same as `e2e` | A 30-second bounded capacity profile. |
| Full corpus | `node scripts/test.mjs all --scope all` | Docker | Starts and removes a test stack | See [What each profile proves](#what-each-profile-proves). |
| Timing baseline | `node scripts/test.mjs benchmark --profile fast` | `setup` | Repeats a profile | Median durations only. |
| Clean warm stacks | `node scripts/test.mjs clean` | Docker | Removes idle or orphan `cronos-test-warm-*` and `cronos-e2e-warm-*` containers and networks. Keeps the local `cronos` stack and its volumes intact. | No orphan warm containers or networks remain. |
| Preview the CI plan | `node scripts/test-plan.mjs --base origin/main` | None | None | The CI jobs and browser specs that the changes since the branch point select (committed, uncommitted and untracked), and why. |
| Context for a subject | `node scripts/agent-context.mjs <subject>` | None | Reads the code; builds its index in memory | The files, rules, guides, and tests of a subject. |
| Proofs for changed files | `node scripts/agent-context.mjs tests <path>...` | None | Reads the code; builds its index in memory | The tests and proof commands for the given files. |
| Write the context snapshot | `node scripts/agent-context.mjs build` | None | Writes the ignored `agent-index.json` at the repository root | A current context snapshot of the repository. |
| Deliver a pull request | `node scripts/deliver-pr.mjs --worktree <path> --branch <name> --title <title> --body-file <path>` | `gh` signed in; a clean branch that contains `origin/main` | Pushes, opens or reuses the pull request, squash-merges it, and so deploys to production | CI is green for the merged commit and its `Deploy check` passed. Stops on everything else, and on a change to the protected core (`PROTECTED_CORE` in the script) until `--owner-approval "<the owner's words>"` records the yes in the pull request. After the merge, the main folder follows `main`. |
| Give a brief to the light agent | `node scripts/delegate-opencode.mjs --worktree <path> --brief <file.md> [--session <id>]` | The `opencode` program, signed in | DeepSeek works and commits in that worktree. `report.md` and `log.txt` go to `.agents/ai-orchestration/runs/` | `OK`, `FAILED`, `TIMEOUT`, or `UNAVAILABLE` after two attempts without any answer. `--session` continues a run for a first, small correction. |
| Check the rules of the agents | `node --test scripts/agent-rules.test.mjs` | None | None | Word limits, links, paths, and adapters of `AGENTS.md`, the skills, and the guides. |
| CI minutes this month | `node scripts/ci-minutes.mjs` | `gh` signed in, or `GITHUB_TOKEN` | Reads the GitHub API | Billed minutes, daily pace, forecast, minutes per workflow, and merged pull requests. |
| Could the repository be public? | `node scripts/public-check.mjs --env-file <file> --private-words <file outside the repository>` | Docker, `gh` signed in | Copies everything that GitHub keeps, also the commits of old pull requests. Reads files, history, messages, CI logs, artifacts, pull requests and reviews; writes to `.test-artifacts/public-check`. Never changes the visibility | One line per check, in Portuguese, and the place of each finding, never its text. A check that could not run is never `OK`. |

Pass extra arguments only after `--`, and only to `fast`, `integration`, and `e2e`.
Pass `--compact` to `fast`, `integration`, `e2e`, `setup`, `all`, or `critical` for concise terminal output (pytest `-q --tb=short --no-header` and summary lines only); full raw logs remain under `.test-artifacts/<runId>/`. Agents always pass `--compact` to these test commands.
A filtered `integration` run (any argument after `--`) skips `backend/tests/contracts/`. The unfiltered run and CI run them.
`e2e` forwards the arguments to Playwright, for example `-g <test title>` to run one scenario.
For `fast --scope backend` and `integration`, a path that starts with `tests/` as the first argument replaces the whole suite: pytest loads only that file (with `-n 0` in `fast`, while multi-file or `-k` runs use `-n 4 --dist=worksteal` unless `-n` or `--numprocesses` is passed).
With `--scope all`, `fast` forwards the same arguments to pytest and Vitest. Use one scope when you forward arguments.

Examples:

```bash
node scripts/test.mjs fast --scope backend -- -k lesson_approval
node scripts/test.mjs fast --scope frontend -- src/test/lessonApprovals.test.js
node scripts/test.mjs fast --scope backend -- tests/unit/test_provision_database.py
node scripts/test.mjs integration -- tests/integration/committed/test_rooms_crud.py
node scripts/test.mjs integration -- -k occurrences
node scripts/test.mjs e2e -- -g "availability matrix"
```

#### Warm test stack

On Windows, a filtered `fast --scope backend` or `integration` run (any argument after `--`) reuses one Docker stack per worktree (`cronos-test-warm-*`) instead of a new one.
The stack keeps PostgreSQL and Redis running, and every run copies the current `backend/` into it, so edits and deletions always count.
Each run still rebuilds the schema with Alembic and empties Redis.

Locally (never in CI), `node scripts/test.mjs e2e --warm` (alias `--reuse-stack`) reuses a warm E2E stack (`cronos-e2e-warm-<hash>`) guarded by a SHA-256 hash over `backend/` (excluding tests), `frontend/src/` (excluding tests), and Docker and build configs (excluding `frontend/e2e/`). It reuses containers only on an identical hash and rebuilds automatically on any application change.

- Each warm stack serves one run at a time. A second concurrent run in the same worktree uses a disposable environment.
- Automatic stale cleanup removes idle or orphan warm containers and networks after three hours or when their worktree is deleted.
- Run `node scripts/test.mjs clean` to remove idle or orphan `cronos-test-warm-*` and `cronos-e2e-warm-*` containers and networks without touching the local `cronos` app stack or its volumes.
- Unfiltered backend runs, `all`, default `e2e` (without `--warm`), and CI always use a disposable environment.

`critical` uses the services of the environment when a database URL is set, as in CI. On Windows without one, it runs on the warm test stack.
It is one step of the CI `backend` job. That job also runs Ruff, the Alembic checks, and the audits.

The E2E inputs are `VITE_CLERK_PUBLISHABLE_KEY` (`pk_test_`), `CLERK_SECRET_KEY` (`sk_test_`), `E2E_CLERK_ADMIN_EMAIL`, and `E2E_CLERK_TEACHER_EMAIL`.
Every email must end with `+clerk_test@example.com`.
Never use live Clerk keys for tests.
The runner reads them from the shell, then fills any missing Clerk input from `~/.cronos/e2e.env` (or the file named by `CRONOS_E2E_ENV_FILE`).
That one file serves every worktree, because each worktree has its own gitignored `.env`.
Write plain `NAME=value` lines. `loadE2eEnvFile` in `scripts/test.mjs` loads only `CLERK_SECRET_KEY`, `VITE_CLERK_PUBLISHABLE_KEY`, and `E2E_CLERK_*` names.

### Frontend package scripts

Run these inside `frontend/`.

| Script | Runs |
| :--- | :--- |
| `npm test` | All Vitest projects once. |
| `npm run test:critical:coverage` | The critical Vitest selection in `src/test/criticalSelection.js` with coverage floors. |
| `npm run verify:critical:fast` | The `frontend` CI job: legal contract, marketing build tests, edge worker test, asset audit, and critical coverage. |
| `npm run verify:checks` | ESLint, both Knip runs, legal contract, marketing build tests, repository script tests, edge worker test, and asset audit. |
| `npm run verify` | `verify:checks`, full Vitest coverage, and the production build. |
| `npm run audit:production` | Production dependency audit. |
| `npm run build` | Vite build, marketing pages, and `revision.json`. |

### Backend checks outside the runner

CI runs these steps in the `backend` job before the critical gate.
Run them locally through the maintenance container, never with a host-side `alembic` against an unknown database.

| Check | Local command |
| :--- | :--- |
| Format and lint | In `backend/.venv`: `ruff format --check .` and `ruff check .` in `backend/`. On Windows with the test image (from the worktree root): `docker run --rm --mount type=bind,source=$PWD,target=/workspace -w /workspace/backend cronos-backend-test:local sh -c "ruff format --check . && ruff check ."` |
| Migration drift | `docker compose --profile maintenance run --rm db-maintenance alembic check` |
| Trigger audit | `docker compose --profile maintenance run --rm db-maintenance sh -c 'DATABASE_URL="$MIGRATION_DATABASE_URL" python -m scripts.audit_triggers'` |
| Integrity audit | `docker compose --profile maintenance run --rm db-maintenance sh -c 'DATABASE_URL="$MIGRATION_DATABASE_URL" python -m scripts.audit_database_integrity'` |
| Local school acceptance | Inside the backend test image (`backend/` workdir): `python scripts/school_acceptance.py --handover-dir <dir> --phase 1`, or from repo root (`backend/.venv`): `python backend/scripts/school_acceptance.py --handover-dir <dir> --phase 1`. Requires `DATABASE_URL` and `BOOTSTRAP_DATABASE_URL` pointing to the same local `cronos_test_*` or `cronos_acceptance_*` database; supports `--phase 1` to `--phase 5` (extensible to phases 1–6) and optional `--cutoff-date`, `--generation-start`, `--preferred-end`, `--hard-end`, `--output-dir`, `--expected-json`; contains no pilot data. `--phase 2` retypes active rooms whose type is `Sala` to the school's Normal type before generating and writes `acceptance-phase-2.json`. `--phase 3` also needs `Disponibilidades.xlsx` in the handover sources: it creates the buildings, imports the proposals, adds a protected role and a meeting, generates through the API, fails on any building, travel, availability, week or role violation, and writes `acceptance-phase-3.json`. `--phase 4 --phase4-choices <file.json>` runs the phase 4 acceptance with the school's choices from the file: it needs a handover folder outside the repository, runs locally and never in CI, and the choices file stays out of git because it holds school values. `--phase 5` takes the same choices: it runs phase 4 and, on the first published timetable, records a week of absence of the busiest teacher and one of at most 11 lessons, moves 10 lessons, creates 3, removes 3 and marks 2 internships through the API, and repeats every check. The next generation must place the removed hours again, leave the internships empty, and give no teacher, class or room two uses at one time, substitutions included. The removed lessons are never joint, of a subject in a row, or of a teacher with hours still to place: see the open risks of [phase 5](../10_school_adaptation_program/PHASE_5_DAILY_OPERATIONS.md#passagem-para-a-fase-seguinte). |

Alembic in `db-maintenance` connects through `MIGRATION_DATABASE_URL` with the `cronos_migrator` role.
The audits read `DATABASE_URL`, which is the RLS-bound `cronos_app` role. CI therefore sets `DATABASE_URL="$MIGRATION_DATABASE_URL"` for them, and so do the commands above.

## Data or Request Flow

### Local stack

1. Copy `.env.example` to `.env` and `backend/.env.example` to `backend/.env`. Use test provider values.
2. Run `docker compose build backend`. `db-maintenance` reuses the `cronos-backend:local` image and cannot build it.
3. Run `docker compose --profile maintenance run --rm provision-db` on a new database or after a password rotation.
4. Run `docker compose --profile maintenance run --rm db-maintenance` to apply migrations.
5. Run `docker compose up -d --build`.
6. Check `http://127.0.0.1:8000/health/live` and `http://127.0.0.1:8000/health/ready`.
7. Open `http://localhost:5173`.

After a frontend change, run `docker compose up -d --build frontend` so the local container serves the new build.

### Work in a worktree

The main folder stays on `main`, because new conversations read their rules from it. Work happens in worktrees, one writer in each.

1. Pick a free worktree from `git worktree list`, never the main folder: `git fetch origin main`, then `git switch -c <branch> origin/main` in it. If none is free, create one with `git worktree add <path> -b <branch> origin/main`; a new worktree needs its own `frontend/node_modules`, which `setup` installs.
2. Run `git config core.fsmonitor false` in it.
3. Prepare it once with `node scripts/test.mjs setup --scope <scope>`.
4. After the delivery, remove a temporary worktree that has no unsaved work (`git worktree remove <path>`), delete the delivered branch, and run `git worktree prune` and `node scripts/test.mjs clean`.

After a rebase with conflicts, compare both versions of the branch with `git range-diff`.
A squash merge does not mark a branch as merged. Its proof is a merged pull request at the same commit.
Before you remove a worktree on Windows, look for folder links: Git follows them and deletes the target.

### Local stack in a worktree

`docker-compose.yml` sets the project name `cronos` and fixed ports. One local stack runs at a time, and it serves the last checkout that built it.

1. Copy `.env` and `backend/.env` from the main checkout into the worktree. The main checkout is the first line of `git worktree list`. Git ignores these files. Never commit or print them.
2. Run `docker compose up -d --build` from the worktree that holds the change.
3. Tell the owner which branch and commit the stack serves (`git log -1 --oneline`). The local `revision.json` does not identify the commit.
For Vite hot reload, run `docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build`.

### Verification by change type

Run the narrowest proof during the TDD cycle. Before the push, run format and lint, the `-k <area>` proofs, and the browser scenarios that you added or changed.
Start the unfiltered `fast` and `integration` proofs as soon as the first version is committed, beside the review. CI on a pull request runs the critical core, not the full corpora.
Give each long command a time limit, for example `timeout 1200 node scripts/test.mjs ...`. Run at most two heavy commands at once, and never while somebody edits the same worktree.
Open the pull request when the change is complete and these proofs passed: CI runs the jobs and browser journeys that the [test plan](../08_security_quality/TESTING_AND_CI.md#test-plan) selects, and the weekly run proves the rest.
`fast --scope backend` skips the tests marked `slow_solver`. The `e2e-runtime` CI job runs the 48-class cases, and the weekly `slow-solver` job runs all of them. Pass `-m slow_solver` only to diagnose a failure of one of those jobs.

| Change | Local proof before the pull request |
| :--- | :--- |
| Documentation or skills only | `node --test scripts/agent-rules.test.mjs` and `git diff --check`. |
| Backend pure logic | `fast --scope backend -- -k <area>`. |
| Backend endpoint, service, or query | `fast --scope backend`, then `integration -- -k <area>`. |
| Migration | `integration`, then the migration drift and audit checks above. |
| Tenant data or RLS | `integration`. Keep `test_rls_database_policies.py` and the tenant isolation tests green. |
| Frontend component or hook | `fast --scope frontend -- <test file>`, then `npm run verify:checks`. |
| Frontend route or user journey | The above, then `e2e --project <name> -- -g <test title>` for the changed scenario when Clerk test inputs exist. CI runs the other journeys that `e2e --changed` selects. |
| Scheduler solver | `fast --scope backend -- -k scheduler`. CI runs the `slow_solver` test in `e2e-runtime`. |
| Scheduler jobs, proposals, or API | `integration -- -k scheduler`. CI does not run `test_scheduler_v1_api.py` or `test_scheduler_v1_lifecycle.py`. |
| Priority benchmark | In the backend test image: `python -m app.scheduler.lab.priority_bench --scenario scale-3 --profile recommended --repetitions 3 --output /workspace/.test-artifacts/priority-bench.json`. Repeat `--scenario` and `--profile` for more cases; use `--scenario pilot-48` for the sample CSV pilot, `--scenario pilot-real` for the realistic pilot school (`lab/realistic_pilot.py`) or `--input /workspace/.test-artifacts/snapshot.json` for a JSON bundle. Keep exported schedules and input bundles under `.test-artifacts/` or another local path, outside source control. |
| CI, runner, or scripts | `npm run test:scripts` in `frontend/`. |

### Manual construction equivalence campaign

The [construction refactor plan](../03_scheduler_engine/CONSTRUCTION_REFACTOR_WBS.md) requires a manual campaign outside CI.
The fast characterization file runs in full in the critical manifest. The campaign file stays outside that manifest.
Capture references before editing production, with the test harness over base commit `5a4fd7d3`.
The harness verifies base source hashes and refuses to replace a different reference.
It stores candidate order, typed fields, input, OR-Tools version, model text, hashes and provenance under `.test-artifacts/construction/base/`.

```bash
node -e "const fs=require('node:fs'); const cp=require('node:child_process'); fs.mkdirSync('.test-artifacts/construction',{recursive:true}); fs.writeFileSync('.test-artifacts/construction/harness-commit.txt',cp.execFileSync('git',['rev-parse','HEAD']));"
node scripts/test.mjs fast --scope backend -- -m slow_solver -k "construction_campaign_period_models_match_frozen_base"
node scripts/test.mjs fast --scope backend -- -m slow_solver -k "construction_campaign_matches_frozen_base and (C01 or C02 or C03 or C04 or C05 or C06 or C07 or C08)"
node scripts/test.mjs fast --scope backend -- -m slow_solver -k "construction_campaign_matches_frozen_base and (C09 or C10 or C11 or C12 or C13 or C14 or C15 or C16)"
node scripts/test.mjs fast --scope backend -- -m slow_solver -k "construction_campaign_matches_frozen_base and (C17 or C18 or C19 or C20 or C21 or C22 or C23)"
node scripts/test.mjs fast --scope backend -- -m slow_solver -k "construction_campaign_update_inputs_match_frozen_base"
node scripts/test.mjs fast --scope backend -- -m slow_solver -k "construction_updates_match_frozen_base"
node scripts/test.mjs fast --scope backend -- -m slow_solver -k "construction_campaign_matches_frozen_base and (C01 or C03 or C17 or C18 or C21 or C23)"
```

This campaign is the explicit exception to the usual local `slow_solver` restriction.
C01–C22 and all update levels require `COMPLETE` with a valid candidate.
C23 preserves the owner-approved base result: exactly `INCONCLUSIVE`, no candidate or quality, `ANNUAL_QUOTA_SEARCH` and `SEARCH_STOPPED`, with the full message and evidence compared.
The C23 exception does not change the solver, curriculum or search limits.
Run realistic profiles in bounded batches and retain each completed reference.
Never capture a new baseline from refactored production.
The same tests capture only when production hashes match the agreed base; otherwise they compare immutable references and write small match receipts under `.test-artifacts/construction/head/`.
Commit the test harness before writing its commit marker. Resume a pending profile with its ID in the filter; do not repeat completed captures.
The update campaign constructs one retained/rebuilt pair per event and reuses it for the five levels, while executing real selection and cost calculation at every level.
Inspect the existing SonarCloud analysis through the pull request check's Details link, then filter Python rule `S3776`.
Record the report URL and each target or extracted function's cognitive complexity; the plan requires a maximum of 15.
Missing analysis leaves the numerical complexity proof unverified. Do not substitute Ruff C901 or add a scanner.

### Inspect without changing state

| Question | Command |
| :--- | :--- |
| Local services | `docker compose ps` |
| Local logs | `docker compose logs --tail 200 <service>` |
| Worker tasks | `docker compose exec worker celery -A app.celery_worker.celery_app inspect registered` |
| Production health and revision | `curl https://api.cronos.pt/health/ready` |
| Frontend revision | `curl https://cronos.pt/revision.json` |
| CI status of a pull request | `gh pr checks <number>` |
| Latest runs on `main` | `gh run list --branch main --limit 5` |

The [Cloud Operations](../09_ops_observability/CLOUD_OPERATIONS.md) guide covers Railway, Cloudflare, Clerk, Hostinger, and Resend.

## Contracts and Invariants

- Tests run only against `cronos_test_db`, `cronos_ci_db`, or the `cronos_test_gw<N>` and `cronos_ci_gw<N>` worker databases. `backend/tests/db.py` enforces this.
- `fast` never starts Docker or installs packages.
- Every isolated stack uses a new project name and generated passwords.
- Only one E2E run can use port `5174` at a time. Integration runs can run in parallel.
- Never run `docker compose down -v` or prune Docker volumes.
- Never point tests at production or at live provider keys.

## States and Transitions

`doctor` -> `setup` -> `fast` (TDD loop) -> `integration` or `e2e` (when relevant) -> pull request CI -> merge -> `Deploy check`.

## What each profile proves

| Profile | Includes | Excludes |
| :--- | :--- | :--- |
| `fast` | Backend unit corpus without the `slow_solver` tests. Vitest without coverage. | Database, Redis, coverage gates, lint, the 48-class CP-SAT test. |
| `critical` | The backend CI test selection with coverage. | Ruff, Alembic drift, audits, the full corpus. |
| `all --scope backend` | Ruff, full unit (without `slow_solver`), integration, and contract corpus with coverage; 70% overall; 100% for `room_eligibility.py`. | The `slow_solver` cases, Alembic drift and downgrade, trigger and integrity audits, `pip-audit`, and the 90% gate for `candidate_validation.py`. |
| `all --scope frontend` | ESLint, both Knip runs, marketing build tests, asset audit, full coverage, build, and production audit. | Legal contract, repository script tests, and the edge worker test. |
| `npm run verify` | Every frontend check except the production audit. | Backend and E2E. |
| CI on a pull request | The `backend`, `frontend`, `e2e-runtime`, and `e2e-browser` jobs that the test plan selects. | The full corpora, the browser journeys of other areas, and the capacity smoke: the weekly run has them. |
| `Weekly` workflow | Every browser journey, the capacity smoke, the full backend and frontend corpora, and every `slow_solver` case. | The critical gates, which pull requests run. |

No local command equals CI. State the exact command when you report a verification result.
Never write "all tests passed" without naming the profile.

## Failure Modes

| Exit code | Meaning |
| :--- | :--- |
| `0` | Success. |
| `1` | A test, gate, or command failed. |
| `2` | Invalid runner arguments. The help text follows. |
| `3` | Invalid environment, for example a wrong tool version, missing E2E input, or busy port. Run `doctor`. |

- `E2E port 5174 is already in use`: another E2E run or local service owns the port. Wait or stop that run.
- A missing `cronos-backend:local` image fails `db-maintenance`. Run `docker compose build backend`.

## Verification Procedure

Validate the relative links of changed Markdown files:

```bash
node -e "const fs=require('fs'),p=require('path');let bad=0;for(const f of process.argv.slice(1)){const t=fs.readFileSync(f,'utf8');for(const m of t.matchAll(/\]\(([^)#\s]+)(#[^)]*)?\)/g)){const l=m[1];if(/^[a-z]+:/i.test(l))continue;if(!fs.existsSync(p.resolve(p.dirname(f),l))){bad++;console.log(f+': '+l)}}}process.exit(bad?1:0)" AGENTS.md README.md documentation/00_getting_started/COMMAND_REFERENCE.md
```

Pass every changed Markdown file as an argument.

## Source Map

- `scripts/test.mjs`
- `frontend/package.json`
- `backend/tests/critical_manifest.json`
- `backend/tests/db.py`
- `frontend/playwright.config.js`
- `docker-compose.yml`, `docker-compose.dev.yml`, `docker-compose.test.yml`, `docker-compose.ci.yml`
- `.github/workflows/ci.yml`, `.github/workflows/deploy-check.yml`

## Related Documents

- [Contributing Guidelines](CONTRIBUTING.md)
- [Testing and CI](../08_security_quality/TESTING_AND_CI.md)
- [Local Runtime](../09_ops_observability/LOCAL_RUNTIME.md)
- [Cloud Operations](../09_ops_observability/CLOUD_OPERATIONS.md)
