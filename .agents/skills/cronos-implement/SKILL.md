---
name: cronos-implement
description: Cronos implementation skill. Use to change anything in the repository - an approved specification, a feature, a fix, tests, or documentation - and to take it to production. Covers size, light agents, proof, review, delivery, and the process log.
---

# Implement

## Goal

The approved behavior in production, with a proof for each criterion.

## You receive

An approved specification, or a small and clear request. Otherwise, use `cronos-specify`.
You are the pro. Write a short technical plan after reading the code, without approval.

## Size

| Size | Who writes | Review |
| :--- | :--- | :--- |
| Small: one behavior, one area | You, alone | One, short |
| Medium: several layers, one sequence | You and one light agent | One, at the end |
| Large: parts with separate files | You and two or three light agents in parallel | One per risky block, and a final one |

One feature is one branch and one pull request, complete: code, tests, guides.

| Level | Claude Code | Antigravity |
| :--- | :--- | :--- |
| Pro | Opus | Neon |
| Light | DeepSeek, `scripts/delegate-opencode.mjs` | DeepSeek, same script |
| Light, in reserve | Sonnet | Helium |

Use the reserve only when the script prints `UNAVAILABLE`. After `FAILED`, `TIMEOUT`, or a poor result, correct the brief or take the work over. The next brief tries DeepSeek again. The final report says when the reserve worked.

## Steps

1. **Prepare.** Correct a red [complete run](../../../documentation/08_security_quality/TESTING_AND_CI.md#nightly-and-weekly-runs) of `main` first. Update a free worktree to `origin/main` ([how](../../../documentation/00_getting_started/COMMAND_REFERENCE.md#work-in-a-worktree)). Keep the plan, progress, decisions, and proofs in `.agents/ai-orchestration/progress.md` of the main folder. After a pause, read it and GitHub.
2. **Delegate.** Each piece goes to a new `cronos-worker` with a closed brief: goal, files that it may change, limits, criteria with exact results, proof command, and what the previous piece delivered. Shared files (models, schemas, migrations) go first, alone. One writer per worktree.
3. **Prove by machine.** Tests, types, format, and build pass before any agent reviews. Use the [proof for the change](../../../documentation/00_getting_started/COMMAND_REFERENCE.md#verification-by-change-type). Start long proofs early, in the background. Never repeat a proof on the same commit.
4. **Look at each changed screen** on the local stack, at 375, 768, and 1440 pixels, with realistic data.
5. **Review.** Give a new `cronos-reviewer` the specification, the diff, the proofs, and the pictures, never your reasons. Correct every confirmed fault, with a failing test first. After two rounds, correct the rest yourself, with machine proofs.
6. **Deliver.** Remove the tests that only helped to write the code. Run [deliver-pr](../../../documentation/00_getting_started/COMMAND_REFERENCE.md#runner-commands) once, in the background. When it stops, correct the cause and run it again.
7. **Close.** Add one line to the [process log](../../PROCESS_LOG.md). Clean temporary worktrees, branches, and stacks. Tell the owner in one line what is in production, and start the next feature.

When the rules change in `main`, read them again from the disk before you continue.

## Proof

- The pull request lists each criterion with its test, command, or picture.
- You alone run proofs with real school data, only on this computer.

## You must not

- decide the product: an open decision goes to the owner;
- leave the approved scope, or mix in an unrelated correction;
- change a test without naming the decision that changed;
- poll, or wait while other work exists;
- read a whole file when a part answers.

## When to stop

- **Ask the owner** only for a product decision that the specification does not cover, or for something irreversible: real data, costs, security, visibility, unsaved work, the protected core. First do all the work that does not depend on the answer.
- **GitHub refuses to run the tests:** follow [When the minutes end](../../../documentation/08_security_quality/TESTING_AND_CI.md#when-the-minutes-end).
- **A piece takes twice the expected time:** change the approach.
- **A delivery is blocked:** continue with the others, and report it at the end.
- **Finished** when all the features of the plan are in production. The last message says, in plain Portuguese: what changed, the proof of each criterion, what remains, and what the owner can try.
