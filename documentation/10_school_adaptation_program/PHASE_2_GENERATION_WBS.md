# WBS — Fase 2, Gerar o ano

## Purpose

Decompõe [PHASE_2_GENERATION.md](PHASE_2_GENERATION.md) em slices. As decisões `F2-D`, os invariantes `F2-I` e os riscos `F2-R01` a `F2-R15` vivem nesse documento.
Este WBS confirma a passagem da fase 1 e acrescenta só o que a leitura do código obrigou a decidir (`W01` a `W15`), os contratos novos, os leitores em falta e os riscos `F2-R16` a `F2-R24`.

**Base:** `main` em `a60c4afe`, última migração `0015_lesson_counted_automatically`. Sem PRs abertos em conflito (apenas Dependabot e os docs antigos #129, #130 e #142).

**Passagem da fase 1 confirmada no código (`a60c4afe`):**

- `C01`: `uq_curricular_assignment_class_subject_teacher` (`scheduler/infrastructure/models.py`), `scheduler/domain/class_curriculum.py` e `build_teaching_units` (`scheduler/domain/teaching_units.py`).
- `C02`: `scheduler_lesson_v1.teacher_id` (`NOT NULL`, migração `0014`), `ScheduledLesson.teacher_id` e `hand_over_future_lessons` (`scheduler/domain/candidate.py`).
- `C03`: `class_subject_module.teacher_id`, `required_minutes`, `order` (`models.py`) e `load_class_modules` (`scheduler/infrastructure/class_modules.py`).
- `C04`: origens `lesson-log:`, `substitution:`, `manual-adjust:` e `opening:`; `settle_past_lessons` (`scheduler/infrastructure/planned_credit.py`); coluna `counted_automatically` (migração `0015`).

## Intended Reader

O orquestrador de cada grupo, os implementadores de cada slice e o revisor independente.

## Prerequisites

O sim do responsável às propostas `(T)` de [PHASE_2_GENERATION.md](PHASE_2_GENERATION.md) e às decisões marcadas com **(vê-se)** neste WBS.

## Decisões do plano

| ID | Decisão | Razão |
| :--- | :--- | :--- |
| W01 | `CandidateSchedule` ganha `unplaced: tuple[UnplacedModule, ...] = ()` com `(assignment_id, module_id, minutes)`. Em `validate_candidate`, exige-se `colocadas + unplaced == residual` e que `unplaced` cubra a cauda dos módulos por ordem (`F2-D05`, `F2-I01`, `C05`). Em `serialization.py`, `"unplaced"` omite-se quando vazio. | Compatível por omissão (`()`), faz `F2-R02` falhar com `COVERAGE_MISMATCH`, impede módulos fora de ordem (`MODULE_MISMATCH`) e preserva os digests atuais. |
| W02 | O modelo exato (`placement_model.py`, `annual_model.py`) não é alargado ao parcial. Só `constructive.py` e `recovery_construction.py` (com construtor parcial local, sem tocar em `placement_model.py`) correm com `allow_partial=True`, sem paragem antecipada (`_gives_up`/`PaceWatch`) e sem `_presence_left_fits` bloquear presenças válidas de docentes com défice. Corre só depois de o caminho completo falhar sem esgotar o tempo (distinguindo `STATUS_INFEASIBLE` de `STATUS_INCONCLUSIVE` em `_unrestricted_fallback`), ou logo de início quando `aggregate_capacity_check` prova défice. `room_assignment.py` e `class_day_compaction.py` preservam `candidate.unplaced`. | Evita o pico de 5,9 GB (`I09`), garante zero regressão nos completos (`F2-I03`, `F2-R03`, `F2-R04`) e preserva `F2-I07` em timeouts. |
| W03 **(vê-se)** | Um candidato parcial com zero aulas (`not candidate.lessons` e saldo > 0) devolve `INFEASIBLE`, nunca proposta vazia; se só 1 unidade conjunta ficar isolada enquanto há outras aulas, entra como `unplaced` com causa `JOINT_NO_COMMON_TIME` (`F2-D01`). Paragem por tempo ou cancelamento devolve sempre `INCONCLUSIVE` ou `CANCELLED` (`F2-I07`). | Evita propor horário vazio e protege `F2-R13`. |
| W04 | Em `allow_partial=True`, quando duas turmas disputam um recurso escasso no mesmo período, ganha a turma com maior razão de horas ainda por colocar face ao saldo inicial (desempate alternado). | Cumpre `F2-D04` e `F2-R05` de forma determinista. |
| W05 | `generate_complete`, `repair_schedule` e `composition.py` recebem `allow_partial: bool = False` no grupo 1. Só `S6` (já com tabela e persistência) liga `allow_partial=True` no worker. Em `publishing.py`, `plan_recovery_allocations` aceita `remaining <= unplaced_minutes` quando `candidate.unplaced` não está vazio (reserva até ao crédito colocado). | Mantém cada PR do grupo 1 seguro em produção e impede crash em `F2-R08` quando há dívida aberta sem espaço antes da data preferencial. |
| W06 | `PlanningSnapshot` ganha `authorized_after_preferred_class_ids: frozenset[int] \| None = None` e `assignment_end_date(assignment)`: quando `None`, mantém o legado (`COMPLETE_GENERATION -> preferred`, `ADAPTIVE_RECOVERY -> hard`); quando `frozenset[int]`, devolve `hard_end_date` só se **todas** as turmas de `assignment.class_ids` estiverem autorizadas (`F2-D15`, `F2-I04`, `F2-I05`). `S7` passa `frozenset(...)` no `snapshot.py` (expandindo `_load_calendar` até `hard_end_date` quando não vazio) e entra em `main` **depois de `S6`**. | Evita regressão em `ADAPTIVE_RECOVERY` em produção entre `S1` e `S6`, cobre aulas conjuntas (`F2-R07`) e mantém digests atuais quando `None`. |
| W07 | Uma aula publicada e **protegida** (janela de estabilidade) depois da data preferencial continua aceite em `lesson_violations` até `hard_end_date`. Aulas futuras **editáveis** depois da data sem autorização saem na atualização e, se não couberem antes, passam a `unplaced` (`F2-I06`, `F2-R09`). | Evita `OUTCOME_FAILED` em atualizações perto da data preferencial sem violar `F2-R09`. |
| W08 **(vê-se)** | Uma proposta `PARTIAL` grava `job.status = "SUCCEEDED"` e `job.result_code = "PARTIAL"`, cria `SchedulerProposalV1` aprovável e marca `last_attempt_incomplete = True` em `jobs.py` e `queries.py` (`RETRY_INCOMPLETE` já existe em `eligibility.py`). Aprovar nunca cria dívida (`F2-D07`, `F2-R10`). | Permite aprovar o horário parcial e gerar novamente sem precisar de mudar outra configuração primeiro. |
| W09 | Em `scheduler_version_unplaced_v1`, cada linha usa o `assignment_id` real de `curricular_assignment` (1 por turma membro em conjuntas), `teaching_unit_key`, `module_id`, `unplaced_minutes` (`CHECK > 0`) e `cause_code`, com `UNIQUE (organization_id, version_id, assignment_id, module_id)`. `_assignment_has_history` (`curriculum.py`) passa a verificar esta tabela. Em `_validate_approval_candidate`, linhas irmãs em desacordo ou `teaching_unit_key` inválida marcam `STALE`. `queries.py` enriquece nomes de turma, disciplina, módulo e professor (e `course_id`/`teacher_id`) sob filtro de escola. | Nunca grava ID sintético de unidade como FK, evita `IntegrityError` ao apagar atribuições e dá os nomes prontos para `DraftPanel.jsx`. |
| W10 | `scheduler_class_deadline_authorization` é única por `(organization_id, school_year_id, class_id)`, com `authorized_by_membership_id`, `authorized_at` e `ON DELETE CASCADE` em `class_id`. Conceder ou retirar chama `record_scheduler_change` (`FUTURE_IMPACTING`); repor o ano apaga as do ano. O serviço chama-se `scheduler_deadline_authorization_service.py` (já coberto por `scripts/test-plan.mjs`). | Cumpre `F2-D14`, evita `IntegrityError` em `resource_removal.py`, invalida propostas pendentes (`F2-R14`) e entra no fingerprint (que também ganha `preferred_end_date`). |
| W11 **(vê-se)** | Tanto em `/schedules` como em `/progression`, a direção vê as turmas autorizadas (quem e quando), pode autorizar (turma a turma ou todas as em falta em `/schedules`) e pode retirar a autorização (`DELETE`, com aviso de que a proposta pendente caduca). | Cumpre `F2-D13`, `F2-D14`, `F2-D16` e `G12` reutilizando o mesmo hook (`ponytail`). |
| W12 **(vê-se)** | Na **Progressão**, ritmo > 35 h/semana mostra etiqueta informativa ("Acima de 35 h/sem") sem alterar o risco sozinho (`M14` é fase 4). A API devolve valores sem arredondar (`F2-D21`, `F2-R12` `3,65`) e a interface formata a 1 casa decimal. | Respeita o corte da fase 4 e o exemplo exato de HO-01 (`80/36 + 40/28`). |
| W13 | `measure_initial_quality`, `CompletionReport`, `RepairSummary` e `measure_priority_metrics` omitem turmas incompletas de `completion_dates` (com `incomplete_class_ids` e `latest_completion_date: date \| None`, `margin_days: int \| None`, `excess_days = 0` se `completion_dates` vazio), aceitando `> preferred_end_date` para turmas autorizadas. Remove-se `metrics["excess_days"] = 0` fixo em `initial_proposal_payload` (`publishing.py:443`). | Evita `ValueError`/`AttributeError` quando todas as turmas ficam parciais e reporta `excess_days` também na 1.ª geração com autorização (`F2-R06`). |
| W14 | Porque `W06` usa `None` por omissão, os testes unitários existentes de recuperação continuam verdes em `S1`; os testes de ciclo de vida que pressupunham `INFEASIBLE` por falta de tempo (com aulas viáveis) passam a verificar `PARTIAL` a partir de `S6`, e os novos testes passam `frozenset(...)` explícito para provar `F2-D15`. | Reflete as substituições intencionais de D10 e D11 sem mexer em testes antigos desnecessariamente. |
| W15 | `progression_service.py` lê currículo via `load_class_modules` (`C03`, nunca só `CurricularAssignment`, para incluir módulos sem professor ativo `F2-R23`), executadas de `C04` (`F2-I08`), futuras da versão ativa excluindo `withdrawn_at IS NOT NULL` e aulas já registadas (`COMPLETED`/`OCCURRENCE`), reconciliando com `scheduler_version_unplaced_v1`. Dias letivos da turma = `grid_dates(max(hoje, início), fim)` sem `blocked_dates`, `class_blocked_dates` (FCT) e `IMPOSSIBLE` (em conjuntas, interseção dos dias das turmas). Risco: `DOES_NOT_FIT` se falta professor ativo, 0 dias com saldo > 0, `unplaced > 0` com autorização ou capacidade até `hard_end_date` < saldo; `NEEDS_EXTENSION` se excede `preferred_end_date` mas cabe até `hard_end_date`; senão `ON_TRACK`. | Elimina ambiguidade de cálculo para `S9` e cobre `F2-D18`–`F2-D25`, `F2-R11`, `F2-R12`, `F2-R21`–`F2-R23`. |

## Contratos novos

| Nome | Sentido |
| :--- | :--- |
| `OUTCOME_PARTIAL = "PARTIAL"` | Novo resultado de sucesso em `scheduler/domain/results.py`, só quando `candidate.unplaced` não está vazio (`F2-I02`). |
| `UnplacedModule` e `CandidateSchedule.unplaced` | Registo imutável `(assignment_id, module_id, minutes)` em `domain/candidate.py`; projeção em `domain/projection.py` (`project_unplaced_modules`). |
| `PlanningSnapshot.authorized_after_preferred_class_ids` | `frozenset[int] \| None = None` de `class.id` autorizadas até `hard_end_date`, com `assignment_end_date(assignment)`. |
| `scheduler_version_unplaced_v1` | Tabela tenant-scoped com RLS forçado, FKs compostos `(organization_id, ...)`, `CHECK (unplaced_minutes > 0)`, `UNIQUE (organization_id, version_id, assignment_id, module_id)`, `cause_code`, `teaching_unit_key`. |
| `scheduler_class_deadline_authorization` | Tabela tenant-scoped com RLS forçado, `UNIQUE (organization_id, school_year_id, class_id)`, `ON DELETE CASCADE` em `class_id`, `authorized_by_membership_id`, `authorized_at`. |
| API de autorizações | `GET /api/v1/scheduler/deadline-authorizations`, `POST /api/v1/scheduler/deadline-authorizations` (`class_ids: list[int]`), `DELETE /api/v1/scheduler/deadline-authorizations/{class_id}`. |
| `scheduler/domain/progression.py` + `GET /api/v1/progression` | Cálculo puro de ritmo, semanas equivalentes, risco (`ON_TRACK`, `NEEDS_EXTENSION`, `DOES_NOT_FIT`) e causas por turma, disciplina, módulo e professor (sem duplicar conjuntas); lê `C03` e `C04`. |

## Inventário acrescentado

Confirmado em `a60c4afe`. Ficheiros não listados em [PHASE_2_GENERATION.md](PHASE_2_GENERATION.md) que a fase 2 toca:

| Ficheiro | Porque muda | Slice |
| :--- | :--- | :--- |
| `scheduler/domain/serialization.py`, `domain/recovery.py`, `domain/oracle.py` | Serializar `unplaced` e `authorized_after_preferred_class_ids`; limite por turma e métricas com incompletas | S1 |
| `scheduler/composition.py` | Encaminhar `allow_partial: bool = False` para `generate_complete` e `repair_schedule` | S3 |
| `scheduler/application/publishing.py`, `domain/diagnostics.py` | Payload parcial, `plan_recovery_allocations` com `unplaced`, remover `excess_days=0` fixo, causas e dias extra | S3 |
| `backend/scripts/privacy.py` (`PRIVACY_TABLES`) | Registar `scheduler_version_unplaced_v1` e `scheduler_class_deadline_authorization` | S5 |
| `scheduler/infrastructure/curriculum.py` | `_assignment_has_history` passa a verificar `scheduler_version_unplaced_v1` | S6 |
| `services/scheduler_fingerprint_service.py`, `school_year_reset_service.py`, `endpoints/scheduler.py` | Fingerprint com `preferred_end_date` + autorizações; limpar no reset; endpoints de autorização | S7 |
| `frontend/src/features/tutorial/tutorialApiAdapter.js` | Mocks de `GET /scheduler/deadline-authorizations` e `GET /progression` | S8, S10 |
| `scripts/test-plan.mjs` | Registar `progression_service.py`, `endpoints/progression.py`, `Progression.jsx`, `features/progression/` e specs E2E | S8, S9, S10 |
| `backend/scripts/school_acceptance.py` | Acrescentar `2: run_phase_2` para a aceitação local com dados reais | S11 |

Testes existentes a ajustar por W14: `test_scheduler_v1_lifecycle.py` (em `S6`, onde `allow_partial=True` liga no worker).

## Riscos novos

| ID | Perigo | Cenário (teste que falha primeiro) | Resultado exato esperado |
| :--- | :--- | :--- | :--- |
| F2-R16 | Ordem de módulos | Candidato parcial deixa horas por colocar no M1 enquanto coloca aulas no M2 da mesma atribuição | `validate_candidate` recusa com `MODULE_MISMATCH` |
| F2-R17 | Qualidade parcial | (a) 1 turma autorizada até `hard_end_date` + 1 incompleta; (b) todas as turmas incompletas | `measure_initial_quality`, `CompletionReport` e `_base_metrics` aceitam sem inventar `origin` nem falhar em `completion_dates` vazio |
| F2-R18 | Horário vazio | Nenhuma aula cabe para nenhuma turma (0 períodos elegíveis em toda a escola) | `OUTCOME_INFEASIBLE`; zero propostas criadas |
| F2-R19 | Aula protegida antiga | Horário publicado tem aula protegida depois da data preferencial sem autorização; correr atualização | A aula protegida mantém-se; atualização termina `COMPLETE` ou `PARTIAL`, nunca `FAILED` |
| F2-R20 | Isolamento | Escola A autoriza turma X e tem horas por colocar; escola B consulta autorizações, propostas e `GET /progression` | Escola B vê zero dados da escola A (`integration` com RLS) |
| F2-R21 | Conjunta na Progressão | Professor com 1 módulo conjunto de 60 h em 2 turmas (30 semanas) | Cada turma conta 60 h; o professor soma 60 h (2,0 h/sem), nunca 120 h |
| F2-R22 | Publicado vs estimativa | `GET /progression` antes e depois de aprovar um horário parcial com 10 h por colocar | Antes: `is_estimate == True`; depois: `is_estimate == False`, `missing_minutes == 600` |
| F2-R23 | Módulo sem professor ativo | Turma com 1 módulo cujo titular está inativo/em falta | `risk_status == "DOES_NOT_FIT"` com causa `MODULE_WITHOUT_TEACHER` |
| F2-R24 | Reposição do ano | Autorizar turma, publicar parcial, repor o ano letivo | Autorizações do ano apagadas; `GET /scheduler/deadline-authorizations` devolve `[]` |

## Slices

Caminhos relativos a `backend/app/`, `backend/tests/` e `frontend/src/`. Testes novos de base de dados em `integration/committed/`. Cada slice é um pull request e atualiza o guia da sua área quando muda um contrato.

| ID | Grupo | Comportamento | Write set | Teste primeiro | Prova | Depende | Tam. |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| S1 | 1 | `[MOTOR]` Contratos de domínio (`OUTCOME_PARTIAL`, `UnplacedModule`), validador parcial, serialização e limite de data por turma (`None` = legado) | `scheduler/domain/results.py`, `candidate.py`, `projection.py`, `candidate_validation.py`, `capacity.py`, `quality.py`, `priority_metrics.py`, `recovery.py`, `serialization.py`, `oracle.py`, `application/contracts.py` | R02, R07 (domínio), R16, R17, F2-I01/I04/I05 em `unit/test_scheduler_partial_validation_v1.py` | `fast --scope backend -- backend/tests/unit/test_scheduler_partial_validation_v1.py` | — | M |
| S2 | 1 | `[MOTOR]` Construção parcial (geração e atualização) sem paragem antecipada nem `_presence_left_fits` bloqueante, maximizando horas, repartindo défices e preservando `unplaced` nas salas/compactação | `scheduler/infrastructure/constructive.py`, `recovery_construction.py`, `class_day_compaction.py`, `room_assignment.py` | R01, R03, R05, R06 em `unit/test_scheduler_partial_construction_v1.py` | `fast --scope backend -- backend/tests/unit/test_scheduler_partial_construction_v1.py` | S1 | M |
| S3 | 1 | `[MOTOR]` Orquestração (`allow_partial=False` por omissão), distinção `INFEASIBLE` vs `INCONCLUSIVE` no fallback, `plan_recovery_allocations` com `unplaced`, causas, dias extra e payload parcial | `scheduler/application/generation.py`, `application/recovery.py`, `application/publishing.py`, `domain/diagnostics.py`, `infrastructure/search.py`, `composition.py` | R01, R04, R05, R08 (com dívida aberta), R09 (motor), R13, R18, R19, F2-I02/I07 em `unit/test_scheduler_partial_orchestration_v1.py` | `fast --scope backend -- -k "scheduler and (partial or generation or recovery)"` | S2 | M |
| S4 | 1 | `[MOTOR]` Fixture da forma da escola piloto (36 turmas, 6 pares, 9 a mais), prova de escala/memória e atualização do spec do motor | `scheduler/lab/pilot_shape.py`, `lab/priority_bench.py`, `tests/unit/test_scheduler_partial_scale_v1.py`, `documentation/03_scheduler_engine/SCHEDULER_V1_TECH_SPEC_V2.md` | R15 (6 turmas rápido + 36 turmas `slow_solver`) | `fast --scope backend -- backend/tests/unit/test_scheduler_partial_scale_v1.py` + medição local 36 turmas | S3 | M |
| S5 | 2 | Contratos partilhados: migração `0016` (2 tabelas com RLS, `UNIQUE` e `ON DELETE CASCADE` em `class_id`), ORM, `PRIVACY_TABLES` e schemas Pydantic | `scheduler/infrastructure/models.py`, `schemas.py`, migração `0016_partial_schedule_and_deadline_auth.py`, `scripts/privacy.py` | Restrições, cascade e RLS em `test_partial_and_deadline_schema.py` | `integration -- -k partial_and_deadline_schema` | Grupo 1 | M |
| S6 | 2 | `[MOTOR]` Persistência, worker (`allow_partial=True`), aprovação parcial sem dívida, `curriculum.py`, `RETRY_INCOMPLETE` (`jobs.py`/`queries.py`) e enriquecimento de nomes na proposta parcial | `scheduler_v1_worker.py`, `scheduler/infrastructure/proposals.py`, `queries.py`, `jobs.py`, `curriculum.py` | R08 (dívida), R10, R14 (parcial), R20 (propostas), W08, W09 em `test_partial_proposal_lifecycle.py` | `integration -- -k "partial_proposal_lifecycle or scheduler_v1_lifecycle"` | S5 | M |
| S7 | 2 | Autorizações depois da data preferencial: serviço, endpoints, `snapshot.py` (`frozenset` + `_load_calendar` até `hard_end_date`), fingerprint e reset do ano | `services/scheduler_deadline_authorization_service.py`, `api/v1/endpoints/scheduler.py`, `scheduler/infrastructure/snapshot.py`, `services/scheduler_fingerprint_service.py`, `services/school_year_reset_service.py` | R06, R07, R08, R09 (via `load_snapshot` + `allow_partial=True`), R14 (autorização), R20 (RLS), R24 em `test_deadline_authorizations.py` | `integration -- -k "deadline_authorizations or fingerprint"` | S5 (merge após S6) | M |
| S8 | 2 | Interface `/schedules`: proposta parcial, causas com nomes, botão explícito de aprovação, listar/autorizar (1 ou todas)/retirar autorizações, distinção de paragem por tempo | `pages/Schedules.jsx`, `components/schedules/DraftPanel.jsx`, `GenerationStatusPanel.jsx`, `features/scheduling/data.js`, `tutorialApiAdapter.js`, `e2e/scheduler/partial-and-authorization.spec.js`, `scripts/test-plan.mjs` | `DraftPanelPartial.test.jsx`, `GenerationStatusPanel.test.jsx` | `fast --scope frontend -- DraftPanelPartial.test.jsx GenerationStatusPanel.test.jsx` | S6, S7 | M |
| S9 | 3 | Progressão backend: regras puras (`W12`, `W15`: ritmo, semanas, risco, causas, conjuntas sem duplicar) e `GET /api/v1/progression` | `scheduler/domain/progression.py`, `services/progression_service.py`, `api/v1/endpoints/progression.py`, `api/api.py`, `schemas.py`, `scripts/test-plan.mjs` | R11, R12, R20 (RLS), R21, R22, R23, F2-I08 em `unit/test_progression.py` e `test_progression_api.py` | `integration -- -k progression` | Grupo 2 | M |
| S10 | 3 | Página **Progressão** (`/progression`): menu, aviso de estimativa, turmas em risco primeiro, detalhe por módulo, professores e autorizar/retirar prazo (cumprindo `real-stack.spec.js`) | `pages/Progression.jsx`, `features/progression/data.js`, `App.jsx`, `components/appNavigation.js`, `features/scheduling/data.js`, `tutorialApiAdapter.js`, `e2e/progression/progression.spec.js`, `scripts/test-plan.mjs` | `Progression.test.jsx`, `featureDataHooks.test.jsx` | `fast --scope frontend -- Progression.test.jsx featureDataHooks.test.jsx` | S9 | M |
| S11 | 3 | Aceitação local com dados reais (`school_acceptance.py --phase 2`), guias atualizados, Glossário e nota de passagem da fase 2 | `scripts/school_acceptance.py`, `documentation/03_scheduler_engine/README.md`, `05_backend_api/API_REFERENCE.md`, `06_frontend_ux/ROUTES_AND_PERMISSIONS.md`, `FRONTEND_ARCHITECTURE.md`, `00_getting_started/GLOSSARY.md`, `10_school_adaptation_program/PHASE_2_GENERATION.md` | Verificação dos 6 pontos de aceitação e `test_school_acceptance.py` | `fast --scope backend -- backend/tests/unit/test_school_acceptance.py` + aceitação local | S10 | M |

## Lanes

| Grupo | Modelo do coordenador | Lanes | Ficheiros quentes |
| :--- | :--- | :--- | :--- |
| 1 | Neon High (grupo só `[MOTOR]`) | Uma só: S1 → S2 → S3 → S4 | Todos os do motor (`candidate.py`, `candidate_validation.py`, `constructive.py`, `search.py`) |
| 2 | Neon Medium | 0: S5. Depois, em paralelo, A: S6 (`[MOTOR]`) e B: S7 (**S6 entra em `main` antes de S7**). Depois: S8 | `scheduler/infrastructure/models.py`, `schemas.py`, migração `0016`: só S5. `proposals.py`/`queries.py`/`curriculum.py`: só A. `snapshot.py`/`endpoints/scheduler.py`: só B |
| 3 | Neon Medium | Uma só: S9 → S10 → S11 | `schemas.py` (S9), `scripts/test-plan.mjs` (S9, S10) |

Os slices `[MOTOR]` correm com esforço High quando disponível; todos os implementadores correm em Helium (ou tier `flash`), um agente novo por slice, e cada PR tem um revisor novo em Neon High (ou tier `pro`/`inherit`).

## Pull requests

| PR | Merge sozinho porque | Prova local antes do PR | Cenário E2E |
| :--- | :--- | :--- | :--- |
| S1 | `unplaced` nasce `()` e `authorized_after_preferred_class_ids` nasce `None` (legado preservado em `COMPLETE_GENERATION` e `ADAPTIVE_RECOVERY`) | `fast --scope backend -- -k scheduler`; `test_backend_foundation_contracts.py` | — |
| S2 | `allow_partial` nasce `False`; todos os fixtures completos mantêm o mesmo horário (R03) | `fast --scope backend -- -k scheduler` | — |
| S3 | `allow_partial=False` por omissão na API e `composition.py`; produção inalterada até S6 | `fast --scope backend -- -k scheduler`; `test_backend_foundation_contracts.py` | — |
| S4 | Apenas fixture em `lab/`, teste de escala e documentação do spec | `fast --scope backend -- backend/tests/unit/test_scheduler_partial_scale_v1.py` + corrida local 36 turmas | — |
| S5 | Tabelas novas vazias e campos opcionais nos schemas; nenhum endpoint nem ecrã os usa ainda | `integration` completo (migração e RLS) + auditoria de migrações | — |
| S6 | Ativa persistência e aprovação de propostas parciais; escolas onde tudo cabe continuam `COMPLETE` | `integration -- -k "scheduler or partial"`; `fast --scope backend -- -k scheduler` | — |
| S7 | Entra depois de S6 (`allow_partial=True` já em produção); atualizações que precisariam de passar a data passam a devolver `PARTIAL` com pedido de autorização | `integration -- -k "deadline_authorizations or scheduler_v1 or fingerprint"` | — |
| S8 | Backend de S6 e S7 já está em `main`; escolas completas veem o ecrã igual | `npm run verify:checks`; `e2e --project app -- -g "partial"` | `scheduler/partial-and-authorization.spec.js`: gerar parcial, ver causas, autorizar/retirar turma, gerar completo e aprovar parcial |
| S9 | Endpoint novo só de leitura (`GET /progression`), sem alteração de escrita | `integration -- -k progression`; `test_backend_foundation_contracts.py` | — |
| S10 | Endpoint de S9 já está em `main`; página nova só para a direção | `npm run verify:checks`; `e2e --project app -- -g "Progressão"` | `progression/progression.spec.js`: abrir Progressão, ver risco/causa, expandir módulos, separador Professores e autorizar/retirar turma |
| S11 | Script local de aceitação + documentação e nota de passagem | `fast --scope backend -- backend/tests/unit/test_school_acceptance.py` + `git diff --check` + links | — |

## Rastreabilidade

| Decisão, invariante ou risco | Slices |
| :--- | :--- |
| F2-D01 a D05, D08, D09 | S1, S2, S3, S4, S8 |
| F2-D06, D07 | S5, S6, S8 |
| F2-D10 a D17 | S1, S2, S3, S5, S7, S8, S10 |
| F2-D18 a D25 | S9, S10 |
| C05 e F2-I01 a I08 | S1 (I01–I05), S2 (I03), S3 (I02, I06, I07), S5–S6 (C05, I01), S7 (I04–I06), S9 (I08) |
| W01 a W15 | S1 (W01, W06, W07, W13, W14), S2 (W02, W04), S3 (W02, W03, W05, W13), S5 (W09, W10), S6 (W05, W08, W09, W14), S7 (W06, W10), S8 (W11), S9 (W12, W15), S10 (W11, W12) |
| F2-R01 a R24 | A coluna "Teste primeiro" de cada slice é a lista de referência. |

## Aceitação com dados reais

Corre no fecho do grupo 3 (`S11`), localmente e nunca em CI, com `backend/scripts/school_acceptance.py --handover-dir <caminho> --phase 2` (sem dados reais no código, `I06`), cumprindo os 6 pontos de [PHASE_2_GENERATION.md](PHASE_2_GENERATION.md#verification-procedure):

1. Gerar o ano da escola piloto (arranque 4 jan 2027, fim preferencial 2 jul, fim obrigatório 30 jul) -> horário para as 36 turmas.
2. Comparar turmas em risco com os [números de controlo](README.md#números-de-controlo) e explicar a diferença sem o limite de 35 h (M14 entra na fase 4).
3. Autorizar as turmas em falta, gerar outra vez e registar as horas ainda por colocar.
4. Conferir à mão a Progressão de 3 turmas e 2 professores contra a DSD e os sumários.
5. Registar tempo e pico de memória do worker na nota de passagem (`I09`).
6. Confirmar o ensaio 3 de HO-03 para excesso de procura num professor.

## Related Documents

- [Programa](README.md)
- [Fase 2 — Gerar o ano](PHASE_2_GENERATION.md)
- [Fase 1 — Dados da escola](PHASE_1_SCHOOL_DATA.md)
- [Command Reference](../00_getting_started/COMMAND_REFERENCE.md#verification-by-change-type)
