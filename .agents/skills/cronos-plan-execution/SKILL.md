---
name: cronos-plan-execution
description: Cronos plan execution skill. Use when you implement a tech spec and WBS, or any feature that spans several slices or pull requests. Covers worktree setup, the slice loop, test budgets, parallel agents, early review, delivery, and progress reports to the owner.
---

# Cronos Plan Execution

Load `cronos-base`, `ponytail`, `cronos-infra`, and the specialist skills for the slices.
Speed comes from fewer hand-offs, strong first proofs, and no duplicated test runs. Never from weaker proof.
Do not add rules that are stricter than [AGENTS.md](../../../AGENTS.md) or this skill. Past slowdowns came from invented rules.

## 1. Preflight (at most 15 minutes)

1. Reuse the permanent worktree `.claude/worktrees/program-runner` (`git config core.fsmonitor false`) across slices and groups: run `git fetch origin main` then `git checkout -B <new-branch> origin/main` after each merge. Create a temporary auxiliary worktree only for a concurrent lane or broad proof. Run frontend/Vitest slices in `program-runner` when it is idle so Vitest uses the real `frontend/node_modules` rather than a Windows directory junction; in an auxiliary worktree without `node_modules`, never run `npm ci` or build a temporary ESLint toolchain — run `node --check` only on `.js`/`.mjs` files (not `.jsx`) there, and run `eslint`, `vitest`, and `e2e --warm` in `program-runner` once integrated (avoiding a second `cronos-e2e-warm-*` stack). Never work in a checkout another session uses.
2. Prepare the worktree once: the runner `setup` for the scopes you need, and the local environment files (see [Local stack in a worktree](../../../documentation/00_getting_started/COMMAND_REFERENCE.md#local-stack-in-a-worktree)).
3. Read the spec and the WBS once. If the plan has an open decision or a slice larger than M, stop and ask the owner. Do not improvise product behavior.
4. Check coexistence: `git worktree list`, open pull requests, and the latest Alembic revision on `origin/main`. Rename your migration now if it collides.
5. Use CI on `main` as the baseline. Do not run full local suites as a baseline.
6. Tell the owner the plan in one message: pull requests, lanes, timeboxes, and the start time.

On Windows: PowerShell 5.1 uses `;` and `$LASTEXITCODE` (never `&&` or `||`), write accented files as UTF-8 without BOM, keep `core.fsmonitor false` in worktrees, and run Python and tests through `node scripts/test.mjs` (Docker on Windows).

## 2. Lanes and hand-offs

A lane is a chain of slices that run one after the other. Each slice gets a new implementer, with a closed brief for that slice only.

- Each slice has its own branch and becomes its own pull request. Name the branch with the slice id.
- The implementer writes the tests, implements, runs the slice proof, commits, and returns. It does not wait for approval, review, CI, or merge.
- Start the implementer of the next slice as soon as the slice before it is committed, from its branch, while that one is in review or CI.
- The implementer of a slice also fixes its review findings: send it only the confirmed findings (SendMessage in Claude Code).
  Resume it only when its context is below about 120k or it stopped less than 5 minutes ago: its cache expires, and the whole context is paid again.
  Otherwise give a new agent the findings, the diff, and the proof commands, on the implementer's model, under 25 turns.
  The coordinator may fix up to about 30 lines in code that it has already read.
- A slice that depends on another lane starts from that lane's branch, or waits until that branch is on `main`. Never copy files between worktrees by hand.
- Run the hot-file slice of the WBS first, alone. Start the parallel lanes from its commit.
- You stay the coordinator. Review each slice once, before its pull request.

## 3. Slice loop

For each slice, in lane order:

1. Write the slice's risk scenarios (`R..`) with the exact expected result from the spec. Run them and see them fail for the expected reason. For a pure search, matching, or allocation function, include a seeded brute-force comparison on small random cases; the reviewer runs it again with other seeds.
   A change to a construction, repair, or compaction pass also needs a seeded random check of its invariants before the first review: the plan is valid, no more minutes stay unplaced, protected and published lessons stay where they must, and two runs give the same result. Vary the lesson lengths, joint classes, and buildings.
2. Implement the smallest change that passes.
3. Run only the slice proof: one test file, a `-k` filter, or one E2E scenario. When a slice removes or renames a schema, database constraint, or UI label, grep `backend/tests/`, `frontend/src/test/`, and `frontend/e2e/` in the same slice to update stale fixtures and specs without weakening assertions.
4. Commit with the slice id, for example `feat(classes): accept module_ids (S2)`.
5. Record the proof for the slice (see the proof record below).

**Stop rule:** when a slice takes twice its timebox, stop. Report the cause and the options to the owner before you continue.

### Proof record

Each slice ends with this record, in the lane report or the commit body:

- The failing command, its exit code, and the failure reason.
- The passing command and its exit code.
- The exact assertion that proves the risk scenario, for example `outcome == "COMPLETE"`.
- For a fixture or scale risk, the measured size next to the number in the risk row, for example `36 classes, 957–1 064 h per class (risk: about 1 000 h)`.

Reject a slice when an assertion accepts more than one outcome without a reason in the spec, or when a test can pass without the new code.
A slice must never raise a limit, a budget, a timeout, or a coverage threshold, or remove an assertion. Stop and ask the owner instead.

## 4. Test budget

The [Command Reference](../../../documentation/00_getting_started/COMMAND_REFERENCE.md#verification-by-change-type) names the commands. Use them at these points only:

| Moment | Proof |
| :--- | :--- |
| Inside a slice | One test file, a `-k` filter, or one E2E scenario. |
| End of a slice with database changes | `integration` with `-k <area>`. A filtered run skips the infrastructure contracts. |
| As soon as the slice is committed, beside its review | Each broad proof that the WBS names for the pull request, once, on that commit. Add the unfiltered `integration` run only for a migration or RLS change. When the proof is a real local run, such as `school_acceptance.py`, start that run here, in the background. A script that has only passed unit tests has not been proven. |
| After the review fixes, before the pull request opens | Format and lint, the `-k <area>` proofs, and each new or changed browser scenario. For a backend change also `tests/unit/test_backend_foundation_contracts.py` and `node scripts/test.mjs critical --scope backend`, the test and coverage step of the CI `backend` job. |
| Full corpus, other areas, and `slow_solver` | The `Nightly` workflow. Do not repeat them locally. CI on the pull request runs the jobs and browser journeys that the [test plan](../../../documentation/08_security_quality/TESTING_AND_CI.md#test-plan) selects. |

- For one backend test file, pass its path relative to `backend/` (e.g. `tests/unit/...`) because the container runs with `/workspace/backend` as `cwd`. Use `-k` only for a filter across files: pytest then loads the whole suite first.
- A slice that changes a file of `CRITICAL_SOURCES` in `backend/tests/critical_selection.py` registers its new unit test file there and regenerates `critical_manifest.json`. Without it, the coverage gate failed one CI round in phase 3 group 4.
- Run the `slow_solver` tests locally only to diagnose a failure of the `e2e-runtime` or `slow-solver` CI job, or when the WBS asks for a local measurement. Run that measurement once, in the background, on the final commit of the slice.
- Give every long local command a time limit, for example `timeout 1200 node scripts/test.mjs ...` in Git Bash. A test that waits on a child process, thread, or future passes a timeout to that wait. A hung child process cost 25 minutes in phase 2 group 1.
- A pull request job that exceeds its budget in `scripts/ci-budget.mjs` fails. Speed up the slowest step or move the test to the nightly run; never raise the budget.
- The broad proofs stay mandatory: CI on the pull request runs only the critical core and the planned browser journeys. They pass before the pull request opens, because a failure after the push costs a second CI round.
- Run the broad proofs in a second, idle worktree at the commit of the slice. The worktree of the slice stays free for the review fixes.
- Fix a broad proof failure together with the review findings, then open the pull request. After the fixes, repeat only the failed proof and the proofs of the area that the fixes touch.
- Do not run `e2e --changed` before the push: CI runs the same selection. Run only the scenarios that you added or changed, plus any scenario that failed in CI.
- Preview the CI plan with `node scripts/test-plan.mjs --base origin/main` before you open the pull request. A plan of "tudo" from a file without an area costs a full run: add the file to its area.
- Never rerun a passing proof on the same commit. Rerun only after the tested files or the environment change.
- When a broad run fails, rerun only the failing tests until they pass, then rerun the broad command once.
- Never run tests while any agent edits the same worktree. The results are not valid.
- While a test runs, write the next test or the next unit in another file. Do not wait for a result that does not decide the next step.
- Unplanned fix: the brief starts with the invariant, what must not change, and one rejected alternative. Review first; start the broad proofs after the last review fix.
- Run at most two heavy jobs at once (a suite with several workers, a real-data run). Repeat a failed timed test alone before you treat it as a defect.
- Run long commands in the background. While they run, review or plan. Do not edit files that the run imports.
- Use `node scripts/test.mjs e2e --warm` when iterating locally on Playwright specs (never in CI).

## 5. Parallel agents

- One writer per worktree. Start each implementer with worktree isolation.
- In Antigravity, isolate writers with `workspace: "share"` / `"branch"` or a dedicated `git worktree`. Under `/swarm`, pin exact models (Helium for readers and implementers, Neon for reviewers); without `/swarm`, `invoke_subagent` uses `Model: "flash"` (or `research`) for readers and implementers and `Model: "pro"` or `"inherit"` for reviewers.
- Run two implementers when two lanes have separate write sets, and at most three. One lane alone is correct when the write sets overlap.
- Give each implementer one closed, compact brief for its slice:
  - The four mandatory practices of [AGENTS.md](../../../AGENTS.md) and the mandatory area specialist skill.
  - The slice's exact risk excerpts (`R..`) with every number in them (class counts, hours, limits), invariants, write set, and forbidden files, without forcing subagents to re-read whole specs or WBS documents of unrelated areas.
  - The base branch or commit to start from.
  - What the slice before it in the lane delivered: files, real names, and deviations. Copy it from the return of that implementer.
  - The risk scenarios with the exact expected results, and the proof command.
  - For a fixture, a first step: build it, print its size (classes, hours per class, periods), and compare it with the risk row before any assertion is written. Stop with BLOCKED when it differs.
  - "Commit the slice and return, or return BLOCKED with the cause. Do not run full suites. Do not change a limit, budget, threshold, or assertion."
  - Return format: status, commits, the proof record, the names that the next slice needs, and deviations from the spec.
- Read the proof record, the committed diff stat, and only these parts of the diff:
  - the assertions behind each `R..` row;
  - every hunk of a migration, of tenant isolation or authentication, and of a hard engine constraint;
  - the lines that a finding names;
  - after a rebase with conflicts, `git range-diff`: a rebase can drop a line without a conflict.
  The full diff belongs to the fresh reviewer. In phase 3 group 4 the coordinator read it too: 90k tokens, read again in 50 answers.
- Do not rerun a proof that the record shows on the same commit.

### Context budget

Every answer reads the whole conversation again, so a long conversation costs more than the model or the effort.

- Use one conversation per group of the WBS, with at most four slices. The WBS and the pull request descriptions carry the state to the next one.
- The owner starts each group in a new conversation. Do not start it as a side session of another conversation: every report of a side session makes the older conversation read itself again.
- Start a group in a fresh usage window of the owner's plan. A window that ends in the middle of a group stops every lane.
- The coordinator does not read whole source files. Give each wide question to a read-only agent on a cheap model, for example Helium (or the `flash` / `research` tier).
  Ask for file paths, line ranges, signatures, and each reader and writer, in at most 60 lines. One question per agent. Run pre-research in parallel with an active implementer or CI (zero wall-clock cost), not serially before the first slice when the WBS already names a small write set.
- A map from a cheap agent is a lead, not proof. Open the exact lines before a decision, a write set, or a finding depends on them.
- Print at most about 8,000 characters per command. Read a diff one file at a time, with `-U1`, and only the hunks listed in [Parallel agents](#5-parallel-agents). Never print a file twice.
- In Claude Code, use the agent type `cronos-worker` for implementers and reviewers when the session offers it (`~/.claude/agents/cronos-worker.md`). It has only the file and shell tools. A `general-purpose` agent starts at about 50k tokens, mostly tools that it does not use.
- Filter command output at the source: failing tests and the last lines, not the full log. Pass `--compact` to `node scripts/test.mjs` locally; the full logs stay under `.test-artifacts/`.
- Cap every subagent at **40–50 turns**. Split Backend, Frontend, E2E, and Docs into one subagent per layer, and batch independent reads and edits in one turn.
- Never poll. Put everything that must finish before your next decision into one background command that prints only its result, then end the turn. After a notification, act or end the turn; do not check again. Phase 3 group 4 spent 16 of 77 coordinator answers on waking up to wait again.
- In Antigravity, set `NotificationTimeoutSeconds: 1260` when you launch `scripts/delegate-opencode.mjs`, just above its 20-minute limit.
- Give a reviewer the diff, the risk table, and the proof records. The reviewer opens other files only to confirm a finding.
- In Claude Code, disconnect the connectors that this repository does not use (mail, cloud files, office documents, desktop control) before a group. Their tool lists are read again on every turn of the coordinator and of each agent.
- Do not leave a large conversation idle for more than one hour and then continue it. Its first answer pays for the whole context again. Start a new conversation.

## 6. Review

- Review once per pull request, as soon as its slice is committed, at the same time as its broad proofs. The implementer of the next slice starts meanwhile. Use a fresh reviewer on the whole diff, with the spec risk table and the proof records as the checklist.
- For migration or schema slices, include a producer-to-consumer cardinality check in the review checklist (confirming the exact rows emitted by downstream consumers against every `UNIQUE` and `FK` constraint) so schema mismatches are caught before the first push.
- When a multi-layer slice is reviewed in two passes (for example Frontend first, then E2E), the second independent review focuses on the fix diff plus the new layer diff while still verifying cross-layer boundaries referenced by the new layer, rather than re-reading unrelated already-reviewed files.
- Use two reviewers at the same time for an engine slice or a diff above about 2 500 lines. Give both the whole diff stat and the whole risk table, split the `R..` rows and files between them, and name one owner for the invariants that cross files (snapshot, fingerprint, validator, model). A reviewer that times out is resumed; an empty reply is never "no findings".
- For an engine slice, one of the two reviewers reads the diff and the other writes and runs a random check of the invariants on a copy in its scratchpad. In phase 4 group 5, reading alone needed up to five review rounds.
- Fix every confirmed finding with a failing test first. Make the fix in the branch of its slice, then rebase the next slice onto it.

## 7. Delivery

One slice is one pull request. It must be safe in production without the next one. Join two slices only when the WBS says so.
Push a pull request only when it is complete: code, tests, the E2E proof that the WBS names, the documentation, and the review fixes.
One complete push gives one CI cycle. Each later push repeats the planned CI.

- Deliver with `node scripts/deliver-pr.mjs`, once, in the background. It takes the branch from the push to the `Deploy check`. The [delivery loop](../cronos-infra/SKILL.md#delivery-loop) of `cronos-infra` says what it checks and what stays with you.
- Do not wait idle for CI. While one pull request is in CI, review the next slice.
- After a squash merge, move the next slice onto `main` without the old commits: `git rebase --onto origin/main <previous-branch> <next-branch>`. Then open its pull request.
- Open a pull request only from a branch on the current `main`. A pull request on top of an unmerged one repeats its CI.
- Before the second pull request of a day, read the forecast of `node scripts/ci-minutes.mjs`. Above 2 700 minutes, join the next slices.
- Put status notes in the pull request description or comments, not in repository files.
- Merge each pull request when its checks are green. After a later fix commit, repeat only the proofs of the area that the fix touches.
- Right after each squash-merge, remove any temporary auxiliary worktree (parallel lanes or proof worktree): verify clean and merged state first (never discard uncommitted or unmerged work), then run `git worktree remove <path>`, `git branch -d <merged-branch>`, `git worktree prune`, and `node scripts/test.mjs clean`.
- Closeout rule per pull request and per group: leave **0** temporary worktrees, **0** merged local branches without an active worktree, and **0** orphan `cronos-test-warm-*` or `cronos-e2e-warm-*` containers or networks.
- Rebase onto `main` at each pull request boundary, not in the middle of a slice.
- For manual checks, rebuild the local stack from the worktree that holds the change. Tell the owner which branch and commit it serves.

## 8. Report

Send the owner one line when a pull request is in production, and a plain-language report at the end of the group:

- What changed for users.
- What was proven, with the exact commands or CI jobs.
- Time used per lane and per pull request against the plan, and the cause of any overrun.
- What remains, and any open product question.

## Anti-patterns

These caused past features to take three to nine hours:

- A lane that stops and waits for the review, the approval, or the CI of a slice before the next one starts.
- A broad proof that ends after the push: its failure repeats the whole CI round.
- One pull request with eight slices in one queue: the first user value arrived after four hours, and one late defect held all of it.
- A ban on commits in worktrees, then files copied by hand between worktrees that went stale.
- Weak first proofs: a test that accepts an impossible outcome, an assertion that never reaches the new path, a raised query budget.
- `slow_solver`, full `fast`, and unfiltered `integration` runs repeated locally, although CI or Nightly runs them.
- A pull request pushed before its E2E proof or documentation was ready, so CI ran twice.
- Manual checks on a local stack built from an old checkout.
- Two agents in one worktree, so tests ran against half-edited files.
- Leaving temporary worktrees, merged local branches, or orphan `cronos-test-warm-*` / `cronos-e2e-warm-*` stacks behind after merge.
- A scale fixture built below the load of its risk row, found by the review: in phase 2 group 1 it cost 45 of 95 minutes and about 13% of the tokens.
- A fixer that reran broad suites: the fixes cost more than the implementation.
- One multi-layer feature in one subagent of more than 50 turns, or a coordinator that polls.
- A hung test run again with a longer limit: seven waits on one forgotten commit cost 22 minutes in phase 3 group 4.
