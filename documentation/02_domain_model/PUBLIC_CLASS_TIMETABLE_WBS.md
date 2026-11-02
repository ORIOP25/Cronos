# WBS — Horário público das turmas

## Purpose

Decompõe o [Tech Spec — Horário público das turmas](PUBLIC_CLASS_TIMETABLE_TECH_SPEC.md) em slices verticais.
As decisões (D), os invariantes (I) e os cenários de risco (R) vivem no spec.

## Intended Reader

Agentes que implementam com o skill `cronos-plan-execution`, e o responsável de produto.

## Prerequisites

O spec aprovado pelo responsável de produto. Base `main` em `0c1b29a3`, Alembic `0009_lesson_approval`.

## What the System Does

### Slices

| ID | PR | Comportamento | Write set | Teste primeiro | Prova | Depende | Tamanho |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| S1 | PR 1 | Contratos partilhados: colunas, função de resolução, desativação e esquemas | `0010_public_class_timetable.py`, `models.py`, `schemas.py`, `test_rls_database_policies.py` | R12 em `test_rls_database_policies.py` | `integration` sem filtro (um filtro salta os contratos) e as verificações de deriva da migração | — | M |
| S2 | PR 1 | O administrador liga, desliga e gera um novo link | `settings_service.py`, `org_settings.py`, `test_public_timetable_settings_api.py` (novo) | R06, R05, R04 (parte do token), R10, R11 | `integration -- -k public_timetable_settings` | S1 | M |
| S3 | PR 1 | Projeção pura: só as chaves públicas e o estado da aula | `scheduler/domain/public_timetable.py` (novo), `tests/unit/test_public_timetable_projection.py` (novo) | R02, R08 na projeção | `fast --scope backend -- -k public_timetable_projection` | S1 | S |
| S4 | PR 1 | Endpoints públicos: resumo da escola e semana da turma, com limite próprio | `services/public_timetable_service.py` (novo), `endpoints/public_timetable.py` (novo), `api/api.py`, `test_public_timetable_api.py` (novo), `API_REFERENCE.md`, `SECURITY_AND_TENANT_ISOLATION.md` | R01, R03, R07, R09, R13, depois R02, R04 e R08 por HTTP | `integration -- -k public_timetable` | S2, S3 | M |
| S5 | PR 2 | A rota `/horario/{token}` serve a app com noindex | `public/_worker.js`, `nginx.conf`, `nginx.ci.conf`, `scripts/edge-worker.test.mjs` | R14 | `npm run test:scripts` | — | S |
| S6 | PR 2 | Separador "Horário público" em /config | `features/schoolConfig/PublicTimetableSection.jsx` (novo), `features/schoolConfig/data.js`, `pages/SchoolConfig.jsx`, `test/SchoolConfigPublicTimetable.test.jsx` (novo), `SCHOOL_CONFIGURATION.md` | R18, depois ligar mostra o link e "Copiar link" | `fast --scope frontend -- src/test/SchoolConfigPublicTimetable.test.jsx` | — | M |
| S7 | PR 2 | Página pública: escola, seletor de turma, semanas limitadas, grelha só de leitura | `App.jsx`, `pages/PublicTimetable.jsx` (novo), `features/publicTimetable/data.js` (novo), `components/WeekGrid.jsx`, `components/WeekNavigator.jsx`, `test/PublicTimetable.test.jsx` (novo), `test/WeekGrid.test.jsx`, `ROUTES_AND_PERMISSIONS.md` | R15, R16, depois D11 e D12 (mensagens) | `fast --scope frontend -- src/test/PublicTimetable.test.jsx src/test/WeekGrid.test.jsx` | — | M |
| S8 | PR 2 | No telemóvel, um dia de cada vez | `pages/PublicTimetable.jsx`, `styles/week-grid.css`, `test/PublicTimetable.test.jsx` | R17 | `fast --scope frontend -- src/test/PublicTimetable.test.jsx` | S7 | S |
| S9 | PR 2 | Jornada completa no browser | `e2e/public-timetable/public-timetable.spec.js` (novo) | Cenário E2E abaixo | `e2e --project <projeto> -- -g "aluno vê o horário da turma"`, depois `e2e --changed` | S5, S6, S7, S8 | S |

Notas para quem implementa:

- **S1:** a função de resolução copia o padrão de `resolve_webhook_organization` (dono, `search_path` e `GRANT`). Substitua `deactivate_organization` com `CREATE OR REPLACE` e mantenha o resto do corpo igual. O `downgrade` repõe o corpo original.
- **S2:** não chame `record_scheduler_change` (I05). Registe o evento com `structlog`, sem o token no log.
- **S4:** o serviço verifica que a turma existe e não está arquivada antes de chamar `week_schedule` (R01). Use `@limiter.limit("300/minute")` nos dois endpoints (I07). A fixture `enabled_rate_limiter` vive hoje em `test_teacher_role_regression.py`: mova-a para `backend/tests/_support/` e importe-a nos dois ficheiros.
- **S5:** no nginx, um `add_header` dentro de um `location` apaga os cabeçalhos do `server`. Use um `map $uri $robots_tag` ao nível do `server` com `add_header X-Robots-Tag $robots_tag always;`: um valor vazio não envia o cabeçalho.
- **S7:** a rota fica fora de `MarketingLayout` e de `RequireAuth`, antes de `path="*"`. A `WeekGrid` recebe `isOperationalEnabled={false}`. `status_label` passa à frente das outras etiquetas; `CANCELLED` usa a classe `zen-state-gap`. O estado vazio da página pública não fala em professores.
- **S9:** escolha o projeto Playwright cujo `testMatch` aceita a pasta nova, ou acrescente-a ao projeto `app` em `playwright.config.js`. O teste usa os dados de semente com um horário aprovado.

### Lanes

| Lane | Slices | Ficheiros quentes |
| :--- | :--- | :--- |
| 0 | S1 | `models.py`, `schemas.py`, migração |
| A | S2 | — |
| B | S3 → S4 | — |
| C | S5 | — |
| D | S6 | — |
| E | S7 → S8 | — |
| F | S9 | — |

A lane 0 corre primeiro e sozinha. As lanes A e B partem do seu commit e correm em paralelo, cada uma na sua worktree.
As lanes C, D e E partem de `main` depois do merge do PR 1 e correm em paralelo. A lane F junta-as no fim.
S2 e S4 escrevem ficheiros diferentes: S2 escreve em `org_settings.py`, S4 escreve em `api.py` e em ficheiros novos.

### Pull requests

| PR | Merge sozinho porque | Prova local antes do PR | Cenários E2E |
| :--- | :--- | :--- | :--- |
| PR 1 (S1–S4) | O link nasce desligado e não há interface: em produção nada muda para ninguém | `integration`, verificações da migração | Nenhum |
| PR 2 (S5–S9) | Usa só endpoints que já estão em `main` | `npm run verify:checks`, `npm run test:scripts`, `e2e --changed` | "o aluno vê o horário da turma pelo link público, sem professores" |

O cenário E2E: o administrador liga o link em /config e copia-o. Um contexto de browser sem sessão abre o link, escolhe uma turma e vê uma disciplina e uma sala.
A página não mostra o nome de nenhum professor. Depois de o administrador desligar o link, o mesmo endereço mostra "Este link não está disponível."

### Rastreabilidade

| Decisão ou risco | Slices |
| :--- | :--- |
| D01, D14 | S4, S7 |
| D02 | S1, S2, S5 |
| D03, D04 | S2, S6 |
| D05, D07, D08 | S3, S4, S7 |
| D06 | S4, S7 |
| D09 | S4 |
| D10 | S5, S7 |
| D11, D12 | S4, S7 |
| D13 | S8 |
| I01, I02 | S3, S4 |
| I03, I04, I06, I07 | S4 |
| I05 | S2 |
| I08 | S5 |
| R01, R03, R07, R09, R13 | S4 |
| R02, R08 | S3, S4 |
| R04, R05, R06, R10, R11 | S2 |
| R12 | S1 |
| R14 | S5 |
| R15, R16 | S7 |
| R17 | S8 |
| R18 | S6 |

## Related Documents

- [Tech Spec — Horário público das turmas](PUBLIC_CLASS_TIMETABLE_TECH_SPEC.md)
- [Command Reference](../00_getting_started/COMMAND_REFERENCE.md)
