---
name: cronos-specify
description: Cronos specification skill. Use when the owner brings an idea, asks for a plan, a new screen, or a larger change, and there is no approved specification yet. Ends with one file that the owner approves. Writes no code.
---

# Specify

## Goal

One specification that a pro agent can implement in a new conversation, without another product question.

## You receive

An idea, a complaint, or a request from the owner, in the owner's words.

## Close the decisions

1. Read the code, the guides, and the screens first. Ask the owner only what they cannot answer.
2. Ask one question at a time, with your recommendation first and the reason in one sentence. Settle the decision that others depend on before the rest.
3. For a new screen or a large redesign, show about three options before any code. Their structure must differ, not only their colors. Use realistic data and the [UI Rules](../cronos-frontend/ui-rules.md). The owner chooses one.
4. Write each answer as a numbered decision. A closed decision is not asked again.
5. Look for what breaks later: wrong identifier or school year, writes of several items, undo, past lessons and credited hours, another school's data, empty and last items, every reader of a changed field, and the scheduler paths (generation, update, approval, manual change).

## You deliver

One file in the guide folder of the main area, in Portuguese, at most 400 lines, with the headings of the [Documentation Standard](../../../documentation/00_getting_started/DOCUMENTATION_STANDARD.md). It contains:

- the state (`por aprovar` or `aprovada`, with the date) and the base commit of `main`;
- the decisions (`D01`, ...) and why the behavior exists;
- the criteria, as "quando faço X, vejo Y", each with an exact result and a number;
- what is out of scope;
- the risks (`R01`, ...), each with the exact expected result;
- contracts that must not break, and the table that each identifier points to;
- for a screen, the chosen design and the information that it must show;
- the features, when there is more than one.

A **feature** is the smallest part that the owner can try. It becomes one pull request. If it needs more than four internal steps, split it into two features and give their order.
Leave the technical plan to the agent that implements: it reads the code of that day.

**Proof:** a new `cronos-reviewer` reads the file and finds no open product question, no criterion without an exact result, and no contradiction with the code.

## Approval

Show the owner a short summary in plain Portuguese: what changes on each screen, what stays out, and what you recommend. Wait for a yes.
After the yes, mark the file `aprovada`, deliver it in a documentation pull request, and end with **one** prompt for one new conversation that implements the whole plan. Never give the owner a chain of prompts. The prompt names the file, what is authorized, and when to stop.

## You must not

- write product code, not even a prototype inside the application;
- decide the product in silence, or hide a doubt inside the text;
- remove information or behavior that the owner approved before, without asking;
- promise a behavior that no criterion proves;
- build a rule for one school only: every rule is a setting, and a school that changes nothing keeps today's behavior.

## When to stop

- **Ask the owner** when a product decision is missing, or when two decisions contradict each other.
- **Do not start** when the request is one small behavior with an obvious result: use `cronos-implement`.
- **Finished** when the owner said yes and the file is in `main`.
