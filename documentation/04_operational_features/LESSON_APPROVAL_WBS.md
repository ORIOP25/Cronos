# WBS — Aprovação de aulas, aula a aula

## Purpose

Decompõe o [tech spec](LESSON_APPROVAL_TECH_SPEC.md) em slices verticais. As regras vivem no spec.

## Slices

| ID | PR | Comportamento | Write set | Teste primeiro | Prova | Depende | Tamanho |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| S1 | PR 1 | Contratos: estados `SUBMITTED`/`REJECTED`, colunas de revisão, remoção do modelo de timesheet, schemas de aprovação e de alertas | `backend/app/models.py`, `backend/app/scheduler/infrastructure/models.py`, `backend/app/schemas.py`, `backend/alembic/versions/0009_lesson_approval.py`, `backend/tests/unit/test_backend_foundation_contracts.py` | constraint aceita `SUBMITTED` | `fast --scope backend -- -k "foundation or schema"` | — | M |
| S2 | PR 1 | Envio pelo professor grava `SUBMITTED` sem crédito; professor não altera aula aprovada | `operations.py`, `endpoints/schedule.py` | R01, R02, R12, R14 | `integration -- -k lesson_approval` | S1 | M |
| S3 | PR 1 | Fim do bloqueio de semana e do fecho semanal | `operations.py`, `occurrences.py`, `services/timesheet_service.py` (apagar), `endpoints/timesheets.py` (apagar), `api/api.py`, `services/member_service.py`, testes de timesheets | testes existentes de registo continuam verdes sem semana | `integration -- -k "occurrences or lesson_log or joint_lesson"` | S2 | M |
| S4 | PR 1 | Lista e decisões do administrador, uma e em lote | `services/lesson_approval_service.py`, `endpoints/lesson_approvals.py`, `api/api.py` | R03–R07, R10, R11, R13 | `integration -- -k lesson_approval` | S3 | M |
| S5 | PR 1 | Bloqueio da geração e alerta do painel | `scheduler/domain/eligibility.py`, `jobs.py`, `queries.py`, `dashboard_service.py`, `dashboard_insights.py`, `test_query_budgets.py` | R08, R09, I06 | `fast --scope backend -- -k "eligibility or dashboard"`, `integration -- -k "lesson_approval or dashboard"` | S4 | M |
| S6 | PR 1 | Professor: estados no modal e na grelha; sai "Submeter semana" | `LessonLogModal.jsx`, `WeekGrid.jsx`, `presentation.js`, `MySchedules.jsx`, `weekSubmission.js` (apagar), testes respetivos | R15 | `fast --scope frontend -- LessonLogModal MySchedules WeekGrid` | S1 | M |
| S7 | PR 1 | Administrador: página "Aprovação de aulas", alerta, mensagem de geração, tutorial, E2E | `pages/LessonApprovals.jsx` (substitui `Timesheets.jsx`), `components/timesheets/TeacherCard.jsx`, `features/operations/data.js`, `App.jsx`, `appNavigation.js`, `Schedules.jsx`, `AlertBar.jsx`, `WeeklyPulse.jsx`, `features/tutorial/*`, `frontend/e2e/*` | R16 | `fast --scope frontend`, `npm run verify:checks` | S6 | M |
| S8 | PR 1 | Documentação | `LESSON_APPROVAL_AND_PROGRESS.md`, `LESSON_EXECUTION.md`, `.agents/skills/cronos-operations/SKILL.md`, guias que citam o fecho semanal | — | link check e `git diff --check` | S5, S7 | S |

## Lanes

| Lane | Slices | Ficheiros quentes |
| :--- | :--- | :--- |
| 0 | S1 | `models.py`, `schemas.py`, migração |
| A (backend) | S2 → S3 → S4 → S5 | `operations.py`, `api/api.py` |
| B (frontend) | S6 → S7 | `features/operations/data.js` |

A lane 0 corre primeiro e sozinha. As lanes A e B partem do seu commit e correm em paralelo, cada uma na sua worktree. S8 corre no fim, depois do merge das lanes.

## Pull requests

| PR | Merge sozinho porque | Prova local antes do PR | Cenários E2E |
| :--- | :--- | :--- | :--- |
| PR 1 | Um só PR: dividir deixaria a página do administrador ou o botão do professor a chamar rotas removidas. Sem escolas em produção (D11). | `integration` completo (migração e RLS), `fast --scope frontend`, `npm run verify:checks` | `weekly-operations.spec.js` sem o passo "Submeter semana". `joint-lessons.spec.js`: o professor envia uma aula conjunta passada, que fica `SUBMITTED`, e o administrador aprova-a em "Aprovação de aulas" antes de gerar. Os restantes cenários são provados nos testes de integração (R01–R14) e de componente (R15, R16). |

## Rastreabilidade

| Decisão ou risco | Slices |
| :--- | :--- |
| D01 | S1, S3, S6, S7 |
| D02, D03 | S2 |
| D04, D07 | S4, S7 |
| D05 | S2, S6 |
| D06 | S2 |
| D08 | S5, S7 |
| D09 | S2 (sem alteração) |
| D10 | S2, S4 |
| D11 | S1 |
| R01, R02, R12, R14 | S2 |
| R03–R07, R10, R11, R13 | S4 |
| R08, R09 | S5 |
| R15 | S6 |
| R16 | S7 |

## Related Documents

- [Tech spec](LESSON_APPROVAL_TECH_SPEC.md)
- [Command Reference](../00_getting_started/COMMAND_REFERENCE.md)
