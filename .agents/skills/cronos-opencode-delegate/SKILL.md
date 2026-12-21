---
name: cronos-opencode-delegate
description: Delegate Cronos implementation slices and review fixes to the OpenCode CLI executor (DeepSeek) while keeping the coordinator/reviewer (Gemini Neon or Claude Opus) focused on planning, briefs, diff review, and delivery.
---

# Cronos OpenCode Delegate

Load `cronos-base`, `ponytail`, and `cronos-plan-execution` first.
Use this skill whenever the owner wants **Gemini Neon (Antigravity)** or **Claude Opus (Claude Code)** to act as orchestrator/reviewer and **OpenCode CLI** (restricted to DeepSeek in the OpenCode dashboard) to execute the code.

## Division of work (save quota)

- **Orchestrator / Reviewer (Neon or Opus):**
  - Align product decisions with the owner (`grill-me` when needed).
  - Write a closed slice brief in a markdown file.
  - Invoke `scripts/delegate-opencode.mjs` once per slice (and again with `--session <id>` for review fixes).
  - Read `report.md` (status, usage, committed diff stat, reply) and the parts of the diff that [section 5](../cronos-plan-execution/SKILL.md#5-parallel-agents) of `cronos-plan-execution` names, not the whole diff. Never read `log.txt` unless status is `FAILED`, `TIMEOUT`, `ERROR`, or `BLOCKED`.
  - Never re-run a passing proof on the same commit.
  - Manage the pull request, CI checks, merge, and plain-language report to the owner.
- **Executor (OpenCode / DeepSeek):**
  - Writes failing tests first, implements the smallest change, runs the narrow slice proof, commits with the slice id and proof record, and returns a short structured summary.

## Exact command

Run the script from a checkout at the current `origin/main` (locally `.claude/worktrees/program-runner`). A checkout on an old branch may not have it. Pass absolute paths. The script passes `--dir <worktree>` to the executor, and the report states how many commits landed in that worktree. Never discard its stdout or stderr: the status line and early errors print there.

```powershell
node scripts/delegate-opencode.mjs --worktree <path-to-worktree> --brief <path-to-brief.md>
```

To **fix review findings** in the same DeepSeek conversation (do not start a fresh fixer):

```powershell
node scripts/delegate-opencode.mjs --worktree <path-to-worktree> --brief <path-to-fixes.md> --session <session-id-from-report>
```

Optional flags:

- `--out <dir>`: custom directory for `report.md` and `log.txt` (default: `.agents/ai-orchestration/runs/<timestamp>/`).
- `--model <id>`: defaults to `opencode-go/deepseek-v4.1-flash` (so OpenCode never falls back to another connected provider such as Codex/OpenAI). Override only if you switch DeepSeek model IDs.
- `--timeout-ms <ms>`: default is `1200000` (20 minutes). In Antigravity, set `NotificationTimeoutSeconds: 1260` on the background command so mid-run wakeups do not burn coordinator tokens. On timeout (`exit=124`), `log.txt` and `report.md` preserve the streamed output and `Session ID` so you can resume with `--session <id>`.
- `--opencode-bin <path>`: override binary path (or set `OPENCODE_BIN`).
- `--dry-run`: writes a preview `report.md` without calling `opencode`.

The script prints **one compact line** to stdout:

```text
OK | exit=0 | session=<id> | report=<path>/report.md | log=<path>/log.txt
```

## Closed slice brief template

Put the brief in a temporary file or inside `.agents/ai-orchestration/runs/<slice>/brief.md`:

```markdown
Apply all four mandatory practices of AGENTS.md: clean code, Clean Architecture, TDD, and Ponytail (full).
Load .agents/skills/cronos-base/SKILL.md, .agents/skills/ponytail/SKILL.md, and <specialist skills>.

Slice: <S1 — short goal>
Worktree / branch: <branch from base commit>
Write set (allowed files): <exact paths>
Do not change: <forbidden files, limits, budgets, timeouts, thresholds, existing assertions>

Risk scenarios and expected results:
- R01: <exact assertion / behavior>

Proof commands:
1. Failing test first (record command, exit code, failure reason).
2. Passing slice proof (record command, exit code, exact assertion).

Commit with Conventional Commit and slice id (include the proof record in the commit body).
Do not run full suites. Do not push or open a PR.

Return format (short):
- Status: DONE | BLOCKED (<cause>)
- Commit(s): <sha subject>
- Proof record: red command/exit/reason, green command/exit, exact assertion
- Deviations from brief: <none or list>
```

## Switching between Neon and Opus

All state lives in Git (worktree + commits + proof record in the commit body) and `<out>/report.md` (including `Session ID`).
If one harness runs out of quota mid-feature:

1. Open the other harness (Antigravity with Neon or Claude Code with Opus).
2. Point it to the active worktree and the latest `report.md`.
3. Continue directly from review, `--session <id>` fix, or PR delivery without losing context or re-running work.

## Rules

- One writer per worktree (`core.fsmonitor false` on Windows).
- Reuse `.claude/worktrees/program-runner` when idle, per `cronos-plan-execution`.
- The script prepends a leaf-executor directive on stdin (no nested delegation, no denied PowerShell cmdlets, no `npm install`, no longer limit for a hung test). Do not repeat it in the brief.
- Do not pass `--auto` bypassing tests or CI gates; the executor still commits locally and never pushes to `main`.
- On `ENOENT`, tell the owner to install the OpenCode CLI (`opencode`) or set `OPENCODE_BIN`.
