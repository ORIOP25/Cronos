# Tech Spec — Orçamento de testes e CI

## Purpose

A CI passa a correr só o que cada alteração precisa e a gastar no máximo 3 000 minutos do GitHub Actions por mês.
Os testes que saíram da CI voltam a correr, todas as noites ou todas as semanas, sem tornar os PRs mais lentos.

**Estado:** em implementação. Os PR 1 e PR 2 do WBS entram juntos num só PR (D03), com a rede noturna e a seleção no mesmo merge. **Base:** `main` em `093e91c9`. Sem migração Alembic.
**Origem:** conversa com o responsável de produto em 1 de novembro de 2026. O repositório volta a privado nesse dia, com o limite de 3 000 minutos do plano GitHub Pro.
A execução vive no [WBS](CI_TEST_BUDGET_WBS.md).

## Intended Reader

Agentes que implementam e o responsável de produto.

## Prerequisites

Nenhum PR tem de entrar antes.
Leia o [AGENTS.md](../../AGENTS.md), o [Testing and CI](TESTING_AND_CI.md) e a [Command Reference](../00_getting_started/COMMAND_REFERENCE.md).
Carregue `cronos-base`, `ponytail` (`full`) e `cronos-infra`.

## What the System Does

### Problema medido em outubro de 2026

| Medida | Valor | Fonte |
| :--- | :--- | :--- |
| PRs fundidos | 156 | `gh pr list --search "merged:2026-10-01..2026-10-31"` |
| Execuções de CI em PRs | 295 (45 do Dependabot) | `gh run list --workflow CI` |
| Minutos cobrados | cerca de 4 340: PRs ~3 840, `main` ~320, deploy check ~190 | soma dos jobs, cada um arredondado ao minuto |
| Custo de uma execução de PR | cerca de 13 min: `e2e-browser` 9,3, `e2e-runtime` 3,0, `backend` 1,6, `frontend` 0,6 | duração dos jobs |
| `e2e-browser` por passo | testes Playwright ~6,6 min, imagens ~1 min, capacity smoke ~0,7 min | passos do job |

Estes números já são com os testes de backend (~5 min antes) e de frontend (~2 min antes) cortados.
Com o repositório privado, os runners `ubuntu-latest` passam de 4 para 2 processadores, por isso cada job fica mais lento.

Os PRs de outubro, pela área alterada:

| Tipo | PRs |
| :--- | ---: |
| Só frontend | 58 |
| CI, scripts ou Docker | 26 |
| Só motor de horários (`backend/app/scheduler`, `backend/tests`) | 24 |
| Backend + frontend | 20 |
| Outro backend | 15 |
| Só documentação ou skills | 13 |

Dos 84 commits `fix` em `main`, cerca de 17 corrigiram o motor numa escola real (testes com escolas pequenas não os viam), cerca de 10 foram decisões de interface, e cerca de 30 corrigiram a própria suite de aceitação (Clerk).

### Decisões do responsável de produto

| ID | Decisão |
| :--- | :--- |
| D01 | Sem servidor dedicado para a CI. Só os runners do GitHub, dentro de 3 000 minutos por mês. |
| D02 | Num PR correm só os fluxos de browser da área tocada, mais um teste rápido (arranque e login). O conjunto completo de browser corre à noite. |
| D03 | Menos PRs: um PR por funcionalidade ou por grupo de correções. Objetivo: cerca de 100 por mês. |
| D04 | O responsável de produto não aprova testes. O sistema decide e corre automaticamente o que for preciso. Os agentes só reportam. |
| D05 | Os testes não são cortados para poupar tempo. Os testes fora da seleção de um PR correm na execução noturna ou semanal. |

### Decisões técnicas

| ID | Decisão |
| :--- | :--- |
| T01 | Um planeador (`scripts/test-plan.mjs`) lê os ficheiros alterados e devolve o plano: que jobs correm e que specs de browser. O mesmo planeador serve a CI e o runner local. |
| T02 | Seguro por omissão: um ficheiro partilhado, um ficheiro de CI ou scripts, ou um ficheiro que nenhuma área conhece faz correr tudo. |
| T03 | Se a última execução noturna em `main` falhou, todos os PRs correm tudo até uma execução noturna voltar a passar. Não há etiquetas nem bloqueios manuais: o PR que corrige prova o conjunto completo. |
| T04 | A CI só corre em PRs prontos. Um PR em rascunho não corre jobs; `ready_for_review` dispara a execução. |
| T05 | A execução noturna corre às 02:00 UTC, só se `main` mudou desde a última execução noturna com sucesso. Corre o corpus completo de backend e frontend, o `e2e` completo e o capacity smoke. |
| T06 | A execução semanal (domingo) corre também os testes `slow_solver`, incluindo a escola-piloto realista com o ano completo (`test_scheduler_realistic_pilot_v1.py`). |
| T07 | Cada job tem um orçamento de minutos. Se o job o ultrapassar, falha e mostra os passos mais lentos. Os agentes nunca sobem um orçamento: aceleram o teste ou passam-no para a execução noturna. O valor inicial de cada orçamento é a mediana das primeiras 10 execuções privadas depois do PR 2, mais 20 %, arredondada ao minuto; fica fixo em `scripts/ci-budget.mjs`. |
| T08 | Distribuição mensal: PRs 1 400, `main` 250, noturna e semanal 600, reserva 750. |
| T09 | Travão automático: se a previsão do mês passar de 2 700 minutos, a execução semanal não corre e a noturna corre só o `e2e` completo, até ao fim do mês. |
| T10 | Um relatório local (`scripts/ci-minutes.mjs`) mostra os minutos do mês, o ritmo diário, a previsão e o número de PRs. Corre no PC, não gasta minutos. |
| T11 | O Dependabot passa a mensal e agrupa as atualizações de cada ecossistema num só PR. |
| T17 | Como o repositório ainda está público (runners de 4 processadores), os orçamentos iniciais são cerca do dobro dos tempos medidos com o plano completo. Depois de 10 execuções privadas, só podem descer. O S6 entra no mesmo PR que a seleção. |
| T13 | Uma folha de estilos partilhada (`frontend/src/styles/`, `index.css`) corre o `frontend` e o teste rápido, que abre todas as rotas de administrador e professor. As folhas de uma área seguem essa área. |
| T14 | Um teste de script (`scripts/*.test.mjs`) corre só o `frontend`, que tem o `test:scripts`. O script em si muda a forma como a CI corre e corre tudo. |
| T15 | A tarefa de manutenção de privacidade corre o `backend` e o job de browser, que prova a tarefa na imagem de produção. |
| T16 | A execução noturna corre `e2e-browser` completo, `full-backend` e `full-frontend`; não repete o `backend`, o `frontend` nem o `e2e-runtime` críticos, que os PRs já correm. |
| T12 | Escada de confiança para testes novos, por esta ordem: fluxo real no browser; pedido HTTP à API com PostgreSQL real; cenário realista do motor; teste unitário só para regras puras do domínio. Um teste que simula a base de dados ou o cliente HTTP para verificar chamadas internas não é aceite. |

### Âmbito

- Planeador e mapa de áreas.
- `ci.yml`: job `plan`, seleção por área, rascunhos, fallback noturno, atalho de `main`, orçamentos.
- Novo workflow `nightly.yml` com o travão de minutos.
- Relatório de minutos, regras de testes nos skills e na documentação, Dependabot mensal.
- `node scripts/test.mjs e2e --changed` para o ciclo local.

### Fora de âmbito

- Runners maiores ou servidores próprios (D01).
- Acelerar a cadeia `app` do Playwright, que corre com um worker porque partilha uma organização Clerk. Fica para depois, se o orçamento noturno apertar.
- Cache de camadas Docker no GitHub Actions. O build das imagens custa ~1 min; só justifica se o orçamento de `e2e-browser` falhar.
- Apagar testes. A seleção desliga testes num PR; não os apaga.

## Why the Behavior Exists

Cortar testes só segura o tempo durante um mês: os testes voltam a crescer com as funcionalidades.
O custo vem do volume (PRs × execuções × `e2e-browser`), não do número de testes de backend ou frontend.
O responsável de produto confia nos fluxos reais de browser e na escola realista. Esses testes passam a correr sempre, mas no nível certo.

## Components and Ownership

### Inventário de leitores e escritores

| Ficheiro | Lê ou escreve | Slice |
| :--- | :--- | :--- |
| `scripts/test-plan.mjs` (novo) | Escreve o plano a partir dos ficheiros alterados e do estado noturno | S2 |
| `scripts/test-plan.test.mjs` (novo) | Cenários R01–R08 | S2 |
| `.github/workflows/ci.yml` | Lê o plano; condições `if` de todos os jobs; atalho `already-verified` | S3, S4, S6 |
| `.github/workflows/nightly.yml` (novo) | Corpus completo, `e2e` completo, `slow_solver` | S1 |
| `scripts/ci-minutes.mjs` (novo) | Lê os jobs da API do GitHub; escreve o relatório e a decisão do travão | S1 |
| `scripts/ci-budget.mjs` (novo) | Lê a duração do job e o orçamento; falha acima | S6 |
| `scripts/test.mjs` | `e2e --changed` lê o planeador; `e2eRunArgs` recebe a lista de specs | S4, S7 |
| `scripts/test.test.mjs` | Testes de `e2eRunArgs` e de `--changed` | S4, S7 |
| `frontend/package.json` | `test:scripts` passa a incluir os testes novos dos scripts | S1, S2, S6 |
| `frontend/playwright.config.js` | Lido, não alterado: os projetos e as dependências ficam iguais | S4 |
| `.github/dependabot.yml` | Intervalo mensal e grupos | S1 |
| `documentation/08_security_quality/TESTING_AND_CI.md` | CI gates, execução noturna, orçamentos, escada de confiança | S1, S5, S6 |
| `documentation/00_getting_started/COMMAND_REFERENCE.md` | Comandos novos e verificação por tipo de alteração | S1, S7 |
| `.agents/skills/cronos-base/SKILL.md` | Regras: um PR por grupo, escada de confiança, nunca subir orçamentos | S1 |
| `.agents/skills/cronos-plan-execution/SKILL.md` | Secção "Test budget" e regra de rascunho até à prova local | S1, S5 |
| `.agents/skills/cronos-infra/SKILL.md` | Execução noturna, fallback, relatório de minutos | S1, S5 |

### Áreas iniciais

Depois do S2, `scripts/test-plan.mjs` é a fonte do mapa. Esta tabela só arranca o trabalho.

| Área | Código (exemplos) | Specs de browser |
| :--- | :--- | :--- |
| `publico` | `frontend/src/pages/marketing`, `features/marketing`, `features/contact`, `features/legal`; `backend/app/contact`, `legal.py` | `marketing-public.spec.js` |
| `autenticacao` | `SignInPage`, `SignUpPage`, `ForgotPasswordPage`, `components/auth`, `features/onboarding`, `features/organization`; `clerk_*`, `session_bootstrap_service.py` | `auth/*`, `year-reset/*` |
| `membros` | `Members.jsx`, `features/members`; `member_*` | `members/*`, `auth/rbac.spec.js` |
| `fundacao` | `Foundation*.jsx`, `features/foundation`; `foundation_service.py`, `internship_flow_service.py` | `foundation/*` sem os de tutorial e horário |
| `catalogo` | `Courses`, `CourseDetails`, `ClassDetails`, `ClassSubjects`, `Subjects`, `Rooms`, `SchoolConfig`, `BulkImport`, `features/catalog`, `schoolConfig`, `imports`; serviços de turma, curso, disciplina, sala, professor, horário-base, disponibilidade, importação | `readiness/class-*`, `readiness/joint-lessons`, `smoke/bulk-removal`, `foundation/teacher-self-service-availability` |
| `horarios` | `Schedules`, `MySchedules`, `features/scheduling`, `timetable`, `readiness`, `components/schedules`; `backend/app/scheduler`, `schedule_service.py`, `grid_*`, `scheduler_*` | `scheduler/*`, `readiness/first-schedule`, `foundation/first-schedule-approval-dashboard` |
| `operacoes` | `Occurrences`, `Timesheets`, `MyProgress`, `MyAvailability`, `features/operations`, `components/timesheets`, `LessonLogModal`; `timesheet_service.py` | `operations/*` |
| `dashboard` | `Dashboard.jsx`, `features/dashboard`, `components/dashboard`; `dashboard_service.py` | `dashboard/*` |
| `tutorial` | `Guide.jsx`, `features/tutorial` | `tutorial/*`, `foundation/tutorial-13steps-navigation` |

Os endpoints em `backend/app/api/v1/endpoints/` seguem a área do serviço que chamam.
O teste rápido é `smoke/real-stack.spec.js` e corre sempre que o `e2e-browser` corre.
`uiux/qa-regressions.spec.js` e `capacity/capacity.spec.js` correm só à noite.

Ficheiros partilhados (correm tudo, T02): `frontend/src/App.jsx`, `main.jsx`, `apiClient.js`, `ApiClientContext.jsx`, `UserQueryProvider.jsx`, `queryClient.js`, `roleAccess.js`, `routeGuards.jsx`, `constants.js`, `index.css`, `styles/`, `utils/`, `hooks/`, componentes genéricos de `components/`, `frontend/e2e/utils/`, `playwright.config.js`, `vite.config.*`, `vitest.config.*`, `package*.json`; `backend/app/models.py`, `schemas.py`, `main.py`, `config.py`, `core/`, `db/`, `middleware/`, `api/deps.py`, `api/api.py`, `backend/alembic/`, `requirements*.txt`; `.github/`, `scripts/`, `docker*`, `Dockerfile*`.

## Data or Request Flow

### Plano de um PR

1. O job `plan` corre em PRs prontos e em pushes para `main`. Junta o atual `already-verified`.
2. Lê os ficheiros alterados entre a base e a cabeça do PR (`git diff --name-only <base>...<head>`), e a conclusão da última execução de `nightly.yml` em `main`.
3. Chama `planFor({ changedPaths, nightlyGreen })` e publica as saídas: `backend`, `frontend`, `runtime`, `browser` (`true` ou `false`), `browserSpecs` (lista ou `all`) e `reason`.
4. Cada job corre com `if` a partir dessas saídas. Um job saltado por `if` conta como sucesso num check obrigatório.
5. O `e2e-browser` passa `browserSpecs` ao Playwright. O Playwright corre as dependências (`setup`, `auth-state`) sozinho.
6. O resumo da execução mostra o `reason`, por exemplo "frontend: operacoes" ou "tudo: ficheiro partilhado apps/x".

### Regras do plano

| Alterado | `backend` | `frontend` | `runtime` | `browser` |
| :--- | :--- | :--- | :--- | :--- |
| Só documentação, skills ou `.md` | não | não | não | não |
| `frontend/` de uma área | não | sim | não | specs da área + smoke |
| `backend/` de uma área | sim | não | só `horarios` | specs da área + smoke |
| `backend/app/scheduler`, ou teste de backend do motor ou dos workers | sim | não | sim | não |
| Outro teste de backend, teste unitário de frontend ou teste de script | só o lado do teste | só o lado do teste | não | não |
| Folha de estilos partilhada (T13) | não | sim | não | smoke |
| Ficheiro partilhado, CI, scripts, Docker ou desconhecido | sim | sim | sim | `all` |
| Execução noturna vermelha | sim | sim | sim | `all` |

O `frontend` passa a incluir o lint, o audit de produção, o Knip e o build, que hoje estão no `e2e-runtime`. O `test:scripts` corre no `frontend` quando `scripts/` muda (o que já é "tudo").
O `e2e-runtime` fica só com os testes de runtime e do motor.

### Push para `main`

O atalho atual pede quatro checks com sucesso. Com a seleção, alguns jobs são saltados de propósito.
O atalho passa a aceitar a execução de CI da cabeça do PR com conclusão `success`, com a mesma árvore Git.
Se a árvore for diferente, `main` corre o plano do diff do commit enviado, não tudo.

### Execução noturna e semanal

`nightly.yml` corre por `schedule` e por `workflow_dispatch`.
O primeiro passo compara `github.sha` com a cabeça da última execução noturna com sucesso, e termina sem jobs se forem iguais.
Depois chama `ci-minutes.mjs --decide`. Com o travão (T09), a semanal não corre e a noturna corre só o `e2e`.
Os jobs reutilizam os passos de `ci.yml` (serviços, credenciais efémeras, stack Compose) e os comandos da [Command Reference](../00_getting_started/COMMAND_REFERENCE.md#runner-commands): o corpus `all --scope all`, o `e2e` completo, o `capacity-smoke` e, ao domingo, `fast --scope backend -- -m slow_solver`.

## Contracts and Invariants

### Identificadores

| Campo | Aponta para |
| :--- | :--- |
| `changedPaths` | caminhos relativos à raiz do repositório, com `/`, de `git diff --name-only` |
| `browserSpecs` | caminhos relativos a `frontend/`, por exemplo `e2e/operations/weekly-operations.spec.js` |
| `nightlyGreen` | `conclusion == "success"` da última execução concluída de `nightly.yml` no ramo `main` |
| área | uma chave do mapa em `scripts/test-plan.mjs` |

### Invariantes

- I01: um caminho que nenhuma regra conhece produz o plano completo.
- I02: cada spec em `frontend/e2e/**/*.spec.js` pertence a pelo menos uma área, ou à lista "só à noite".
- I03: com `nightlyGreen == false`, o plano é sempre completo.
- I04: num PR em rascunho, nenhum job corre.
- I05: um check obrigatório saltado pelo plano nunca fica pendente: o job existe e é saltado por `if`, nunca por `paths` no gatilho do workflow.
- I06: o atalho de `main` nunca aceita uma execução falhada nem cancelada.
- I07: um orçamento ultrapassado falha o job; nunca é só um aviso.
- I08: a execução noturna corre o conjunto completo de browser pelo menos uma vez por cada dia com merges, salvo com o travão, que mantém o `e2e`.

## Failure Modes

| Situação | Resultado visível |
| :--- | :--- |
| Orçamento ultrapassado | O job falha com "Orçamento de `<job>`: `<real>` min de `<limite>` min" e manda acelerar o passo mais lento ou mover o teste para a execução noturna. A duração de cada passo está no registo do job. |
| Execução noturna vermelha | A execução seguinte de cada PR corre tudo e o resumo diz "tudo: execução noturna vermelha em `<sha>`". |
| API do GitHub indisponível no `plan` | O plano é completo (I01). Nunca reduz a seleção por falta de dados. |
| Spec sem área | `test-plan.test.mjs` falha e nomeia o spec (I02). |
| Travão ativo | O resumo da execução noturna diz "travão: previsão `<n>` min, semanal suspensa". |

## Cenários de risco

| ID | Perigo | Cenário (teste que falha primeiro) | Resultado exato esperado | Ficheiro de teste |
| :--- | :--- | :--- | :--- | :--- |
| R01 | Vazio | `changedPaths = ["documentation/x.md", ".agents/skills/y/SKILL.md"]` | `backend`, `frontend`, `runtime`, `browser` são `false` | `scripts/test-plan.test.mjs` |
| R02 | Seleção | `["frontend/src/pages/Timesheets.jsx"]` | `frontend == true`, `backend == false`, `browserSpecs` == specs de `operacoes` + `e2e/smoke/real-stack.spec.js` | `scripts/test-plan.test.mjs` |
| R03 | Partilhado | `["frontend/src/apiClient.js"]` | `browserSpecs == "all"` e os quatro jobs `true` | `scripts/test-plan.test.mjs` |
| R04 | Desconhecido | `["frontend/src/novapasta/x.jsx"]` | plano completo, `reason` nomeia o ficheiro | `scripts/test-plan.test.mjs` |
| R05 | Motor | `["backend/app/scheduler/domain/constraint_policy.py"]` | `backend == true`, `runtime == true`, `browser == false` | `scripts/test-plan.test.mjs` |
| R06 | Várias áreas | `["frontend/src/pages/Dashboard.jsx", "backend/app/services/timesheet_service.py"]` | specs de `dashboard` e de `operacoes` + smoke, sem repetidos; `backend` e `frontend` `true` | `scripts/test-plan.test.mjs` |
| R07 | Noturna vermelha | R01 com `nightlyGreen = false` | plano completo | `scripts/test-plan.test.mjs` |
| R08 | Spec órfão | cada ficheiro de `frontend/e2e/**/*.spec.js` | pertence a uma área ou à lista "só à noite"; o teste nomeia os órfãos | `scripts/test-plan.test.mjs` |
| R09 | Orçamento | job com 7,2 min e orçamento 6 | `ci-budget.mjs` sai com código 1 e a mensagem de Failure Modes | `scripts/ci-budget.test.mjs` |
| R10 | Minutos | 1 400 min ao dia 12 de um mês de 30 dias | previsão 3 500, `decide()` devolve `throttle == true` | `scripts/ci-minutes.test.mjs` |
| R11 | Arredondamento | job de 61 s | conta 2 min; job saltado conta 0 | `scripts/ci-minutes.test.mjs` |
| R12 | Checks obrigatórios | PR só de documentação | os quatro checks `backend`, `frontend`, `e2e-runtime`, `e2e-browser` aparecem como saltados e o PR pode ser fundido | prova no PR 2 |
| R13 | Dependências Playwright | `browserSpecs = ["e2e/operations/weekly-operations.spec.js", "e2e/smoke/real-stack.spec.js"]` | correm `setup`, `auth-state` e os 2 specs; nenhum outro spec | `scripts/test.test.mjs` (`e2eRunArgs`) e prova no PR 2 |
| R14 | Atalho de `main` | cabeça do PR com `e2e-browser` saltado pelo plano e execução `success`, mesma árvore | `verified == true` | prova no PR 2 |
| R15 | Rascunho | PR aberto em rascunho, depois marcado pronto | 0 jobs no rascunho; 1 execução completa do plano em `ready_for_review` | prova no PR 2 |
| R16 | Noturna sem mudanças | `main` igual à última noturna com sucesso | a execução termina no primeiro passo, sem jobs de testes | prova no PR 1 (`workflow_dispatch` duas vezes) |

## Coexistência

Os PRs abertos a 1 de novembro de 2026 não tocam em `.github/workflows/` nem em `scripts/`, exceto os do Dependabot (#216 em `actions/setup-python`).
Funda o #216 antes do PR 2 ou refaça-o depois, porque `ci.yml` muda.
Existem várias worktrees de funcionalidades; nenhuma toca em `ci.yml` em `main`. Confirme com `git worktree list` e `gh pr list` antes de cada PR.
Não há migração Alembic.

## Verification Procedure

| PR | Prova |
| :--- | :--- |
| PR 1 | `npm run test:scripts` em `frontend/`; `workflow_dispatch` de `nightly.yml` no ramo do PR, duas vezes (R16); link check e `git diff --check`. |
| PR 2 | `npm run test:scripts`; R12, R13, R14 e R15 na própria CI do PR e num PR de teste só de documentação, fechado depois. |
| PR 3 | `npm run test:scripts`; uma execução do PR mostra o passo de orçamento verde; `node scripts/test.mjs e2e --changed` local mostra só os specs da área. |

Depois do PR 3, o relatório de minutos (T10) corre uma vez por semana e o resultado vai para o responsável de produto em números simples: minutos gastos, previsão, PRs.

## Source Map

- [`.github/workflows/ci.yml`](../../.github/workflows/ci.yml)
- [`.github/workflows/deploy-check.yml`](../../.github/workflows/deploy-check.yml)
- [`.github/dependabot.yml`](../../.github/dependabot.yml)
- [`scripts/test.mjs`](../../scripts/test.mjs)
- [`frontend/playwright.config.js`](../../frontend/playwright.config.js)
- [`backend/tests/critical_manifest.json`](../../backend/tests/critical_manifest.json)
- [`frontend/src/test/criticalSelection.js`](../../frontend/src/test/criticalSelection.js)

## Related Documents

- [WBS — Orçamento de testes e CI](CI_TEST_BUDGET_WBS.md)
- [Testing and CI](TESTING_AND_CI.md)
- [Command Reference](../00_getting_started/COMMAND_REFERENCE.md)
