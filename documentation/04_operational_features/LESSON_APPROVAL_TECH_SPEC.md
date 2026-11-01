# Tech Spec — Aprovação de aulas, aula a aula

## Purpose

O fecho semanal desaparece. O professor regista cada aula e o administrador aprova ou rejeita essa aula logo a seguir, sem esperar pelo fim da semana.
**Estado:** pronto para implementação. **Base:** `main` em `854338f9`, Alembic `0008_schedule_priorities`.

## Intended Reader

Agentes que implementam e o responsável de produto.

## Prerequisites

Nenhum.

## What the System Does

### Decisões de produto

| ID | Decisão |
| :--- | :--- |
| D01 | Deixa de existir a submissão semanal. Saem a tabela `teacher_weekly_timesheet`, as rotas `/api/v1/timesheets` e o bloqueio de semana. |
| D02 | Quando o professor clica em "Aula Dada", a aula fica "A aguardar aprovação" e aparece de imediato ao administrador. Nada é creditado. |
| D03 | A aula só conta (progresso, dívida, histórico do gerador) depois de o administrador a aprovar. |
| D04 | O administrador rejeita com motivo obrigatório. O professor vê o motivo, corrige e volta a enviar. A aula volta a "A aguardar aprovação". |
| D05 | Uma aula aprovada fica fechada para o professor. O administrador continua a poder corrigir o registo, como hoje. |
| D06 | Quando é o administrador a registar "Aula Dada", a aula fica aprovada no mesmo passo. |
| D07 | O administrador pode aprovar ou rejeitar todas as aulas pendentes de um professor num só pedido. Um motivo serve o lote inteiro. O pedido aplica tudo ou nada. |
| D08 | Não é possível gerar um horário novo, nem uma alteração de grelha, enquanto existir uma aula a aguardar aprovação ou uma falta comunicada sem decisão. |
| D09 | O fluxo de faltas não muda: o professor comunica, o administrador decide em Faltas e Ocorrências. |
| D10 | Numa aula conjunta, aprovar ou rejeitar aplica-se à aula lógica inteira. As turmas ausentes ficam como falta logo no envio, como hoje. |
| D11 | Não há migração de dados: existem 0 escolas em produção. |

### Âmbito e fora de âmbito

Dentro: estados novos dos registos, envio pelo professor, aprovação e rejeição (uma e em lote), bloqueio da geração, página "Aprovação de aulas", alerta do painel, remoção do fecho semanal.
Fora: notificações por email, reabertura de uma aula aprovada pelo professor, estágio (o fluxo de estágio trata `SUBMITTED` e `REJECTED` como "não concluída", tal como hoje trata a ausência de registo).

## Why the Behavior Exists

A escola quer fechar cada aula assim que termina. O gerador trata como passado tudo o que está concluído. Uma aula que ninguém reviu não pode contar como passado, e o gerador não pode correr enquanto existirem aulas por rever.

## Components and Ownership

### Inventário de leitores e escritores

| Ficheiro | Lê ou escreve | Slice |
| :--- | :--- | :--- |
| `backend/app/scheduler/infrastructure/models.py` (`SchedulerLessonLogV1`) | estados e colunas de revisão | S1 |
| `backend/app/models.py` (`LessonLogStatus`, `LessonLog`, `TeacherWeeklyTimesheet`, `TimesheetStatus`, `Teacher.timesheets`) | estados, colunas, remoção | S1 |
| `backend/alembic/versions/0009_lesson_approval.py` | migração | S1 |
| `backend/app/schemas.py` (timesheet, dashboard alerts, aprovação) | contratos | S1 |
| `backend/app/scheduler/infrastructure/operations.py` (`record_lesson_log`, `_apply_lesson_log`, `record_operational_lesson_log`, `_complete_joint_substitution`, `assert_week_open`, `week_schedule`, `_week_log_states`) | envio, aprovação, bloqueio de semana, payload da semana | S2, S3 |
| `backend/app/api/v1/endpoints/schedule.py` (rotas `/log`) | encaminhamento professor/administrador | S2 |
| `backend/app/scheduler/infrastructure/occurrences.py` (`_locked_weeks`, `_require_open_week`, `assert_week_open`) | bloqueio de semana | S3 |
| `backend/app/services/timesheet_service.py`, `backend/app/api/v1/endpoints/timesheets.py`, `backend/app/api/api.py` | removidos | S3 |
| `backend/app/services/lesson_approval_service.py` (novo), `backend/app/api/v1/endpoints/lesson_approvals.py` (novo) | lista e decisões | S4 |
| `backend/app/scheduler/domain/eligibility.py`, `backend/app/scheduler/infrastructure/jobs.py` (`_eligibility_facts`, `enqueue_generation`, `enqueue_grid_change`), `queries.py` (`_eligibility`) | bloqueio da geração | S5 |
| `backend/app/services/dashboard_service.py`, `backend/app/scheduler/domain/dashboard_insights.py` (`is_missing_log`) | alerta e sumários em falta | S5 |
| `backend/app/services/member_service.py` (histórico do professor) | remoção da referência a timesheets | S3 |
| `frontend/src/components/LessonLogModal.jsx`, `WeekGrid.jsx`, `utils/presentation.js` | estados visíveis | S6 |
| `frontend/src/pages/MySchedules.jsx`, `features/operations/weekSubmission.js` | remove "Submeter semana" | S6 |
| `frontend/src/pages/Timesheets.jsx` → `LessonApprovals.jsx`, `components/timesheets/TeacherCard.jsx`, `features/operations/data.js`, `App.jsx`, `components/appNavigation.js` | página de aprovação | S7 |
| `frontend/src/pages/Schedules.jsx` (`ELIGIBILITY_MESSAGES`) | mensagem de bloqueio | S7 |
| `frontend/src/components/dashboard/AlertBar.jsx`, `WeeklyPulse.jsx` | alerta e atalho | S7 |
| `frontend/src/features/tutorial/*` | passo do tutorial | S7 |
| `frontend/e2e/utils/clerk-helpers.js`, `frontend/e2e/smoke/real-stack.spec.js`, `frontend/e2e/operations/weekly-operations.spec.js` | rotas e jornada | S7 |
| Testes de timesheets e contratos (`test_timesheets*.py`, `test_joint_lesson_timesheets.py`, `test_query_budgets.py`, `test_backend_foundation_contracts.py`, `test_preflight_service.py`) | remoção ou adaptação | S3 |

## Data or Request Flow

### Modelo de dados (migração `0009_lesson_approval`)

- `scheduler_lesson_log_v1.status` aceita também `SUBMITTED` e `REJECTED` (atualizar `ck_scheduler_lesson_log_v1_status`).
- O tipo `lessonlogstatus` ganha `SUBMITTED` e `REJECTED` (`ALTER TYPE ... ADD VALUE`).
- As duas tabelas de registo ganham `reviewed_at` (timestamptz, nulo), `reviewed_by_membership_id` (int, nulo, FK composta para `organization_membership` com `organization_id`) e `rejection_reason` (varchar 500, nulo).
- Sai `teacher_weekly_timesheet` e o tipo `timesheetstatus`.

Porque estados no próprio registo: todos os leitores que hoje contam `COMPLETED` (histórico do gerador em `snapshot.split_version_history`, progresso, dívida, painel) ignoram `SUBMITTED` e `REJECTED` sem alteração. A publicação de uma versão já move a linha do registo para a nova aula.

### Envio pelo professor

`PUT /schedule/lessons/{id}/log` e `PUT /schedule/operational-blocks/{id}/log` mantêm o contrato de pedido.
Quando o ator não é administrador e `status == "COMPLETED"`, o serviço grava `SUBMITTED` em vez de `COMPLETED` e não escreve execução.
A resposta devolve `status: "SUBMITTED"` (`SchedulerV1LessonLogResponse.status`, `LessonLogRead.status`).
O resto do fluxo fica igual: aula terminada, turmas ausentes de aula conjunta passam a `OCCURRENCE`, falta comunicada passa a `OCCURRENCE`.
Num bloco de substituição conjunta, o envio grava `SUBMITTED` nos blocos das turmas presentes e não cancela os blocos das turmas ausentes.

### Decisão do administrador

`GET /api/v1/lesson-approvals` (administrador): uma linha por aula lógica em `SUBMITTED`, ordenada por data e hora.

| Campo | Significado |
| :--- | :--- |
| `kind` | `"lesson"` ou `"operational_block"` |
| `id` | `scheduler_lesson_v1.id` de uma das aulas irmãs, ou `operational_schedule_block.id` |
| `teacher_id`, `teacher_name` | professor da aula ou do bloco |
| `date`, `start_time`, `end_time` | data e horas locais |
| `subject_name`, `class_names` | disciplina e turmas presentes |
| `summary`, `notes`, `submitted_at` | conteúdo enviado e `logged_at` |

`POST /api/v1/lesson-approvals/decisions` (administrador), corpo `{decision: "APPROVE" | "REJECT", reason: str | null, items: [{kind, id}]}` com 1 a 500 itens.
Resposta `{decided: n}`.

- `APPROVE`: para cada item, chama o registo existente com `status="COMPLETED"`, o resumo e notas gravados, `membership_id = logged_by_membership_id` (o autor continua a ser o professor) e as turmas ausentes iguais às irmãs em `OCCURRENCE`. Em blocos conjuntos, as turmas ausentes são os blocos sem registo `SUBMITTED`. Grava `reviewed_at` e `reviewed_by_membership_id`.
- `REJECT`: passa as linhas `SUBMITTED` da aula lógica a `REJECTED` com `rejection_reason`, `reviewed_at` e `reviewed_by_membership_id`. Não toca na execução.
- Tudo numa transação. Um item que não está em `SUBMITTED` devolve 409 `lesson_not_pending` e nada é gravado.

### Payload da semana (`week_schedule`)

- Saem `week_timesheet_status`, `timesheet_id` e o motivo `week_locked`.
- `lesson_log_status` pode valer `SUBMITTED` ou `REJECTED`. Entra `rejection_reason`.
- Numa aula planeada em `SUBMITTED` ou `REJECTED`, `occurrence_status` é `null` e `can_create_occurrence` é `true`. Um bloco de substituição mantém `occurrence_status = "SUBSTITUTED"`, porque descreve a falta de origem.
- Num bloco de substituição, o professor só envia `COMPLETED`. Outro estado devolve 422 `invalid_lesson_log_status`.
- `can_complete` é verdadeiro quando a aula terminou e o registo não está `COMPLETED`.

### Geração

`EligibilityFacts` ganha `pending_reviews: int`. `generation_eligibility` devolve o bloqueio `PENDING_REVIEWS` quando é maior que 0 e não há trabalho ativo.
A contagem soma, no ano ativo: registos v1 `SUBMITTED`; registos de bloco `SUBMITTED`; registos v1 `OCCURRENCE` com `decision IS NULL` e `withdrawn_at IS NULL`.
`enqueue_generation` devolve 409 `pending_reviews` com a mensagem "Existem aulas ou faltas por rever. Aprove ou rejeite antes de gerar um horário." `enqueue_grid_change` aplica a mesma regra.
`GET /scheduler/status` mostra o bloqueio em `eligibility.blocker`.

### Interface

- Professor (`/my-schedules`): sai "Submeter semana". O modal mostra "A aguardar aprovação" (editável, "Guardar alterações" volta a enviar), "Rejeitada: <motivo>" (editável, "Aula Dada" volta a enviar) e "Aprovada" (só consulta).
- Administrador (`/lesson-approvals`, menu "Aprovação de aulas"): lista de professores com o número de aulas pendentes; à direita, a tabela das aulas pendentes do professor com "Aprovar" e "Rejeitar" por linha, mais "Aprovar todas" e "Rejeitar todas". Rejeitar abre um modal com motivo obrigatório.
- Painel: o alerta "aulas por aprovar" leva a `/lesson-approvals`. `DashboardAlerts.pending_timesheets` e `oldest_pending_timesheet_week` passam a `pending_lesson_approvals` e `oldest_pending_lesson_date`.
- Horários: o botão de gerar mostra a mensagem de `PENDING_REVIEWS`.

## Contracts and Invariants

### Identificadores

| Campo | Aponta para |
| :--- | :--- |
| item `id` com `kind="lesson"` | `scheduler_lesson_v1.id` (qualquer irmã da aula lógica) |
| item `id` com `kind="operational_block"` | `operational_schedule_block.id` |
| `teacher_id` | `teacher.id` |
| `reviewed_by_membership_id` | `organization_membership.id` |

### Invariantes

- I01: `SUBMITTED` e `REJECTED` nunca têm execução nem dívida associadas.
- I02: Só `COMPLETED` conta como aula dada em progresso, dívida e histórico do gerador.
- I03: Só o administrador muda um registo para `COMPLETED` ou `REJECTED`.
- I04: O professor não altera um registo `COMPLETED` (409 `lesson_approved`, "Esta aula já foi aprovada. Peça ao administrador para a corrigir.").
- I05: Todas as consultas filtram por `organization_id`.
- I06: Sumários em falta contam `None`, `REVOKED` e `REJECTED`; `SUBMITTED` não conta.

## States and Transitions

| De | Para | Quem |
| :--- | :--- | :--- |
| sem registo, `REJECTED`, `OCCURRENCE` sem decisão | `SUBMITTED` | professor ("Aula Dada") |
| `SUBMITTED` | `SUBMITTED` | professor (edição) |
| `SUBMITTED` | `COMPLETED` | administrador (aprovar, ou "Aula Dada") |
| `SUBMITTED` | `REJECTED` | administrador (rejeitar) |
| sem registo, `SUBMITTED`, `REJECTED` | `OCCURRENCE` | professor ou administrador (falta) |

## Failure Modes

| Código | HTTP | Mensagem |
| :--- | :--- | :--- |
| `lesson_not_pending` | 409 | "A aula de <data> <hora> já não está a aguardar aprovação." |
| `rejection_reason_required` | 422 | "Indique o motivo da rejeição." |
| `lesson_approved` | 409 | ver I04 |
| `pending_reviews` | 409 | ver Geração |
| erros do registo existente na aprovação (por exemplo `occurrence_active`) | 409 | mensagem existente; nada é gravado |

## Cenários de risco

| ID | Perigo | Cenário (teste que falha primeiro) | Resultado exato esperado | Ficheiro de teste |
| :--- | :--- | :--- | :--- | :--- |
| R01 | Histórico | Professor envia "Aula Dada" | `log.status == "SUBMITTED"` e 0 linhas novas em `CurricularExecution` | `backend/tests/integration/committed/test_lesson_approval.py` |
| R02 | Leitores do gerador | Aula `SUBMITTED` no passado | `split_version_history` não a põe no histórico | `test_lesson_approval.py` |
| R03 | Histórico | Administrador aprova | `status == "COMPLETED"`, minutos executados iguais ao crédito da aula, `logged_by_membership_id` do professor | `test_lesson_approval.py` |
| R04 | Reversão | Rejeitar e voltar a enviar | `REJECTED` com motivo, depois `SUBMITTED` com `rejection_reason` limpo | `test_lesson_approval.py` |
| R05 | Escrita múltipla | Aprovar todas com um item já aprovado | 409 `lesson_not_pending`, os outros itens continuam `SUBMITTED` | `test_lesson_approval.py` |
| R06 | Aula conjunta | Envio com uma turma ausente e aprovação | irmã presente `COMPLETED` com crédito, irmã ausente `OCCURRENCE` sem crédito | `test_lesson_approval.py` |
| R07 | Substituição conjunta | Envio de bloco conjunto com uma turma ausente, aprovação | bloco presente `COMPLETED`, bloco ausente `CANCELLED` | `test_lesson_approval.py` |
| R08 | Bloqueio | Gerar com 1 aula `SUBMITTED` | 409 `pending_reviews`; com 0, o pedido passa | `backend/tests/unit/test_scheduler_eligibility*.py` e `test_lesson_approval.py` |
| R09 | Bloqueio | Gerar com 1 falta sem decisão | 409 `pending_reviews` | `test_lesson_approval.py` |
| R10 | Tenant | Decisão sobre aula de outra organização | 404 e nada gravado | `test_lesson_approval.py` |
| R11 | Permissões | Professor chama `/lesson-approvals` | 403 | `test_lesson_approval.py` |
| R12 | Fecho | Professor altera aula aprovada | 409 `lesson_approved` | `test_lesson_approval.py` |
| R13 | Vazio | Rejeitar sem motivo ou só espaços | 422 `rejection_reason_required` | `test_lesson_approval.py` |
| R14 | Administrador direto | Administrador regista "Aula Dada" | `COMPLETED` e crédito imediato | `test_lesson_approval.py` |
| R15 | Interface | Professor com aula rejeitada | o modal mostra o motivo e "Aula Dada" | `frontend/src/test/LessonLogModal.test.jsx` |
| R16 | Interface | "Aprovar todas" | um pedido com todos os itens do professor | `frontend/src/test/LessonApprovals.test.jsx` |

## Coexistência

Nenhum PR aberto toca nestes ficheiros. A migração é `0009_lesson_approval`, a seguir a `0008_schedule_priorities`.
As worktrees antigas de `fix/catalog-timesheet-school-date` e `feat/ui-operations-consistency` tocam em timesheets; não estão em PR aberto.

## Verification Procedure

Ver o [WBS](LESSON_APPROVAL_WBS.md) e a [Command Reference](../00_getting_started/COMMAND_REFERENCE.md#verification-by-change-type).

## Source Map

Ver o inventário acima.

## Related Documents

- [Lesson Execution](LESSON_EXECUTION.md)
- [Occurrences and Substitutions](OCCURRENCES_AND_SUBSTITUTIONS.md)
- [Lesson Approval and Progress](LESSON_APPROVAL_AND_PROGRESS.md)
