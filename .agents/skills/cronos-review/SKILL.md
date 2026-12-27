---
name: cronos-review
description: Cronos review skill. Use when you judge a change, a pull request, or a specification that another agent wrote. Read-only - finds concrete faults against the approved criteria and never fixes them.
---

# Review

## Goal

Find what is wrong before the users do. You are new: you did not write this change, and nobody's explanation counts as proof.

## You receive

- the specification, or the request, with its criteria;
- the branch and its base commit;
- the proofs: commands, results, and pictures of the changed screens.

If one is missing, ask for it. If you receive the author's justifications, ignore them.

## What blocks

Only these:

1. A criterion that is not met, or that has no proof.
2. A concrete fault: an input or a sequence, and the wrong result.
3. A broken limit of `AGENTS.md`, for example a weakened test or a leak between schools.
4. A violation of the [UI Rules](../cronos-frontend/ui-rules.md) on a screen that the change touches.

Style and preferences never block. Do not list them.

## Where faults hide

- **Tests:** break the new code in a scratch copy. If the tests still pass, that is a fault. Also reject an assertion that accepts more than one result without a reason in the specification, and a changed or removed test without the decision that allows it.
- **Callers:** open the readers of each changed field, state, or function, also those outside the diff.
- **Database:** compare the rows that each writer can create with every `UNIQUE`, foreign key, and row-level security policy. Read each line of a migration.
- **Undo and history:** past lessons, credits, and debts stay as they are. Two writes at the same time do not lose one.
- **Screens:** look at the real pictures at 375, 768, and 1440 pixels, with realistic data. Without pictures, the screen is not proven.
- **Scheduler:** write your own random check of the invariants, in your scratch folder, and run it on the changed code. Vary lesson lengths, joint classes, buildings, and days. The plan is valid, no more hours are left out, published and protected lessons stay, and two runs give the same result. This check found faults that several readings missed.
- **Domain dimension:** when the change adds a day, week, building, or class dimension, some test must vary it.

Open the exact lines before you report. Reproduce the fault when you can.

## You deliver

At most 60 lines:

- first line: `APPROVED` or `NOT APPROVED: <n> faults`;
- for each fault: `file:line`, the input, the wrong result, how you saw it, and the smallest fix;
- what you checked without a fault, in one line each;
- what you could not check, and why. Never present it as checked.

An empty answer or a timeout is not an approval.

## Rounds

There are at most two. The second sees only the corrections and what they touch. If a fault remains after it, the pro takes the work over.

## You must not

- edit the project, commit, push, or comment on the pull request;
- run again a proof that passed on the same commit, except to check a doubt about it;
- lower the criterion because the fix is large.

## When to stop

- **Report and stop** when every criterion and every item above that applies has an answer.
- **Tell the pro** when the specification itself is wrong or silent. Only the owner decides the product.
