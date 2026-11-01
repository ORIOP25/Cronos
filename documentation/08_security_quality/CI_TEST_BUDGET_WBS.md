# WBS — Orçamento de testes e CI

## Purpose

Decompõe o [Tech Spec — Orçamento de testes e CI](CI_TEST_BUDGET_TECH_SPEC.md) em slices verticais.
As decisões (D), as decisões técnicas (T), os invariantes (I) e os cenários de risco (R) vivem no spec.

## Intended Reader

Agentes que implementam com o skill `cronos-plan-execution`, e o responsável de produto.

## Prerequisites

O spec em `main`. Base `main` em `d0c2b5e6`. Sem migração.
O PR 1 entra antes do PR 2: a execução noturna tem de existir antes de os PRs deixarem de correr o browser completo (D05).

## What the System Does

### Slices

| ID | PR | Comportamento | Write set | Teste primeiro | Prova | Depende | Tamanho |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| S1 | PR 1 | Execução noturna e semanal com travão de minutos; relatório local; Dependabot mensal; regras de testes nos skills e na documentação | `.github/workflows/nightly.yml`, `scripts/ci-minutes.mjs`, `scripts/ci-minutes.test.mjs`, `frontend/package.json` (`test:scripts`), `.github/dependabot.yml`, `TESTING_AND_CI.md`, `COMMAND_REFERENCE.md`, `cronos-base`, `cronos-plan-execution`, `cronos-infra` | R10, R11 em `scripts/ci-minutes.test.mjs` | `npm run test:scripts`; R16 por `workflow_dispatch` | — | M |
| S2 | PR 2 | Planeador com o mapa de áreas | `scripts/test-plan.mjs`, `scripts/test-plan.test.mjs`, `frontend/package.json` (`test:scripts`) | R01–R08 em `scripts/test-plan.test.mjs` | `node --test scripts/test-plan.test.mjs` | S1 | M |
| S3 | PR 2 | Job `plan` (junta `already-verified`); `if` de cada job a partir do plano; rascunhos não correm; atalho de `main` pela conclusão da execução | `.github/workflows/ci.yml` | R12, R14, R15 (prova no PR) | CI do PR 2 e um PR de teste só de documentação | S2 | M |
| S4 | PR 2 | `e2e-browser` corre só `browserSpecs`; capacity smoke sai do PR; lint, audit, Knip e build passam para o `frontend` | `.github/workflows/ci.yml`, `scripts/test.mjs` (`e2eRunArgs`), `scripts/test.test.mjs` | R13 em `scripts/test.test.mjs` | `npm run test:scripts`; CI do PR 2 | S3 | M |
| S5 | PR 2 | Documentação do plano, da seleção e do fallback noturno | `TESTING_AND_CI.md`, `cronos-infra`, `cronos-plan-execution` | — (verificar cada afirmação no código) | link check e `git diff --check` | S4 | S |
| S6 | PR 3 | Orçamento por job com os valores medidos (T07) | `scripts/ci-budget.mjs`, `scripts/ci-budget.test.mjs`, `.github/workflows/ci.yml`, `.github/workflows/nightly.yml`, `frontend/package.json`, `TESTING_AND_CI.md` | R09 em `scripts/ci-budget.test.mjs` | `npm run test:scripts`; CI do PR 3 | S5 e 10 execuções privadas | M |
| S7 | PR 3 | `node scripts/test.mjs e2e --changed` corre localmente os specs do plano contra `origin/main` | `scripts/test.mjs`, `scripts/test.test.mjs`, `COMMAND_REFERENCE.md` | `--changed` com `Timesheets.jsx` alterado passa a Playwright só os specs de `operacoes` e o smoke | `npm run test:scripts`; uma execução local | S2 | S |

### Lanes

| Lane | Slices | Ficheiros quentes |
| :--- | :--- | :--- |
| 0 | S1 | `frontend/package.json` (`test:scripts`) |
| A | S2 → S3 → S4 → S5 | `.github/workflows/ci.yml` |
| B | S7 | `scripts/test.mjs` (depois de S4) |
| C | S6 | `.github/workflows/ci.yml` (depois de S5) |

`ci.yml` é o ficheiro quente: S3, S4 e S6 mudam-no em sequência, nunca em paralelo.
S7 só começa depois de S4, porque os dois mudam `e2eRunArgs`.

### Pull requests

| PR | Merge sozinho porque | Prova local antes do PR | Cenários E2E |
| :--- | :--- | :--- | :--- |
| PR 1 | Só acrescenta cobertura: os PRs continuam a correr tudo. | `npm run test:scripts` | `e2e` completo na execução noturna disparada à mão |
| PR 2 | Reduz a seleção dos PRs com a rede noturna já ativa; partilhado ou desconhecido corre tudo (T02). | `node --test scripts/test-plan.test.mjs`, `npm run test:scripts` | `smoke/real-stack.spec.js` e os specs da área que o próprio PR seleciona |
| PR 3 | Os orçamentos usam números medidos; `--changed` é só local. | `npm run test:scripts` | nenhum |

Cada PR abre em rascunho e só fica pronto depois da prova local (T04, D03).
Na execução, o PR 1 e o PR 2 entram juntos num só PR: a rede noturna e a seleção chegam ao `main` no mesmo merge, por isso D05 continua cumprido e há um ciclo de CI a menos.

### Rastreabilidade

| Decisão ou risco | Slices |
| :--- | :--- |
| D01, T08 | S1, S6 |
| D02 | S2, S4 |
| D03 | S1 (regra nos skills), S5 |
| D04 | S1, S3, S6 |
| D05, T05, T06, I08 | S1 |
| T01, T02, I01, I02 | S2 |
| T03, I03 | S2, S3 |
| T04, I04 | S3 |
| T07, I07 | S6 |
| T09, T10 | S1 |
| T11 | S1 |
| T12 | S1 |
| I05, I06 | S3 |
| R01–R08 | S2 |
| R09 | S6 |
| R10, R11, R16 | S1 |
| R12, R14, R15 | S3 |
| R13 | S4 |

## Related Documents

- [Tech Spec — Orçamento de testes e CI](CI_TEST_BUDGET_TECH_SPEC.md)
- [Testing and CI](TESTING_AND_CI.md)
- [Command Reference](../00_getting_started/COMMAND_REFERENCE.md)
