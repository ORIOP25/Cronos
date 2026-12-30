# Tech Spec — Horário público das turmas

## Purpose

Os alunos consultam o horário da sua turma num link público da escola, sem conta e sem login.
O link mostra sempre o horário aprovado. Quando a direção aprova um horário novo, o link mostra-o logo, salvo os dias por publicar quando **Publicar por períodos** está ligado (D06).

**Estado:** pronto para implementação. **Base:** `main` em `0c1b29a3`, Alembic `0009_lesson_approval`.
**Origem:** decisões fechadas com o responsável de produto em 2 de novembro de 2026.
A execução vive no [WBS](PUBLIC_CLASS_TIMETABLE_WBS.md).
**Nota (Fase 6):** com **Publicar por períodos** ligado, o resumo público inclui `publish_by_periods_enabled` e `published_until`. A semana só devolve dias até `published_until` e a página mostra *"Publicado até \<data\>"*. Uma aula de grupo é mostrada como **Aula de grupo** (`group_lesson: true`).

## Intended Reader

Agentes que implementam e o responsável de produto.

## Prerequisites

Nenhum PR tem de entrar antes.
Leia o [AGENTS.md](../../AGENTS.md), a [School Configuration](SCHOOL_CONFIGURATION.md), as [Occurrences and Substitutions](../04_operational_features/OCCURRENCES_AND_SUBSTITUTIONS.md), a [Security and Tenant Isolation](../08_security_quality/SECURITY_AND_TENANT_ISOLATION.md) e a [Command Reference](../00_getting_started/COMMAND_REFERENCE.md).
Siga `AGENTS.md` e carregue `cronos-backend`, `cronos-operations` e `cronos-frontend`.

## What the System Does

### Problema

Hoje só a direção e os professores veem horários no Cronos. Os alunos não têm conta.
Sempre que o horário muda, um professor tem de o partilhar à mão com cada turma.

### Comportamento atual observado

| Área | Comportamento | Fonte |
| :--- | :--- | :--- |
| Horário semanal | Só existe com login. Devolve o professor, o módulo, o sumário e o estado do registo de cada aula. | `backend/app/api/v1/endpoints/schedule.py` `get_week_schedule`; `operations.py` `week_schedule` |
| Versão mostrada | `week_schedule` lê a versão `ACTIVE` do ano letivo ativo. Uma proposta pendente só aparece com `proposal_id`. | `operations.py` `active_year_and_version` |
| Faltas | Uma substituição esconde a aula original e mostra o bloco do substituto. Uma decisão `GAP` fica na aula original. As aulas retiradas por estágio não aparecem. | `operations.py` `week_schedule` (`hidden_lesson_ids`, `withdrawn`) |
| Isolamento | Todas as tabelas da escola têm RLS forçada. O contexto da escola vem do login (`resolve_principal`). | `backend/app/api/deps.py`; `backend/app/db/tenant.py` |
| Rotas sem login | O worker da Cloudflare e o nginx só servem a app nas rotas que conhecem. | `frontend/public/_worker.js`; `frontend/nginx.conf`; `frontend/nginx.ci.conf` |
| Limite de pedidos | O limite padrão é 50 pedidos por hora por IP. | `backend/app/core/ratelimit.py` |

### Decisões de produto

| ID | Decisão |
| :--- | :--- |
| D01 | Cada escola tem um único link público, com um seletor de turma. O link nunca mostra horários de professores. |
| D02 | O link é secreto e impossível de adivinhar: `https://cronos.pt/horario/{token}`. |
| D03 | O link está desligado por defeito. Em /config, um separador "Horário público" tem um interruptor para ligar e desligar. Desligar e voltar a ligar mantém o mesmo link. |
| D04 | O administrador pode gerar um novo link, depois de confirmar. O link antigo deixa de funcionar logo. |
| D05 | Cada aula mostra só a disciplina e a sala. Não mostra nada sobre professores: nem nome, nem abreviatura, nem identificador. |
| D06 | O aluno navega pelo intervalo de semanas do ano letivo ativo (`minWeek` a `maxWeek`). A página abre na semana atual (limitada a esse intervalo). Com **Publicar por períodos** ligado, não são devolvidas aulas depois do último dia publicado (`published_until`) e o ecrã mostra *"Publicado até \<data\>"*. |
| D07 | As faltas mostram o estado real da aula. Uma aula com substituto mostra a disciplina dada pelo substituto. Uma aula com decisão "Falta" mostra "Sem aula". O motivo nunca aparece. |
| D08 | Uma falta registada que ainda não foi decidida aparece como aula normal. Só a decisão da direção muda o que o aluno vê. |
| D09 | O link mostra só o horário aprovado. Uma proposta pendente nunca aparece. |
| D10 | A página tem "noindex": os motores de busca não a indexam. |
| D11 | Um link desligado, antigo ou inventado mostra a mesma mensagem: "Este link não está disponível." A mensagem não revela se a escola existe. |
| D12 | Sem horário aprovado, a página mostra "O horário ainda não está disponível." |
| D13 | No telemóvel, a página mostra um dia de cada vez, com botões para mudar de dia. Abre no dia de hoje. |
| D14 | A página mostra o nome da escola no título. O seletor lista as turmas não arquivadas, por ordem alfabética. |

### Âmbito e fora de âmbito

Dentro: o separador em /config, os endpoints de administração e públicos, a página pública, o noindex e a documentação.
Fora: horários de professores, contas de alunos, calendário ICS, códigos QR, notificações, incorporação noutro site (`frame-ancestors 'none'` mantém-se) e etiquetas de feriado ou estágio nas células.

## Why the Behavior Exists

A escola quer divulgar cada alteração de horário sem trabalho manual e sem criar contas para os alunos.
Um horário de turma com disciplina e sala não identifica ninguém. O nome do professor é um dado pessoal, por isso não sai (D05).
O link secreto e o noindex dão a privacidade mínima sem o custo de uma autenticação.

## Components and Ownership

### Inventário de leitores e escritores

| Ficheiro | Lê ou escreve | Slice |
| :--- | :--- | :--- |
| `backend/alembic/versions/0010_public_class_timetable.py` | Cria as colunas, a função `resolve_public_timetable_organization` e substitui `deactivate_organization` | S1 |
| `backend/app/models.py` `OrganizationSettings` | Colunas `public_timetable_enabled` e `public_timetable_token` | S1 |
| `backend/app/schemas.py` | `PublicTimetableSettingsRead`, `PublicTimetableSettingsUpdate`, `PublicTimetableRead`, `PublicWeekSlotRead` | S1 |
| `backend/tests/contracts/test_rls_database_policies.py` | Contrato da função nova e da desativação | S1 |
| `backend/app/services/settings_service.py` | Lê e escreve o interruptor e o token | S2 |
| `backend/app/api/v1/endpoints/org_settings.py` | `GET`, `PUT` e `POST .../regenerate` em `/school/settings/public-timetable` | S2 |
| `backend/app/scheduler/domain/public_timetable.py` (novo) | Projeção pura de `week_schedule` para o contrato público | S3 |
| `backend/app/scheduler/infrastructure/operations.py` `week_schedule` | Só leitura: a projeção reutiliza-o sem alterações | S3, S4 |
| `backend/app/services/public_timetable_service.py` (novo) | Resolve o token, define o contexto da escola, lê turmas, grelha e semana | S4 |
| `backend/app/api/v1/endpoints/public_timetable.py` (novo) | `GET /public/timetables/{token}` e `GET /public/timetables/{token}/week` | S4 |
| `backend/app/api/api.py` | Regista o router público | S4 |
| `frontend/public/_worker.js` | Serve a app em `/horario/{token}` com `X-Robots-Tag` | S5 |
| `frontend/nginx.conf`, `frontend/nginx.ci.conf` | A mesma rota e o mesmo cabeçalho, local e em CI | S5 |
| `frontend/src/features/schoolConfig/PublicTimetableSection.jsx` (novo) | Separador "Horário público" | S6 |
| `frontend/src/features/schoolConfig/data.js` | Hooks de leitura e escrita do interruptor e do token | S6 |
| `frontend/src/pages/SchoolConfig.jsx` | Acrescenta o separador a `TAB_DEFINITIONS` | S6 |
| `frontend/src/App.jsx` | Rota `/horario/:token` fora de `RequireAuth` e de `MarketingLayout` | S7 |
| `frontend/src/pages/PublicTimetable.jsx` (novo) | Página pública | S7, S8 |
| `frontend/src/features/publicTimetable/data.js` (novo) | Pedidos sem token, como `features/contact/data.js` | S7 |
| `frontend/src/components/WeekGrid.jsx` | Aceita `slot.status_label` e um texto de estado vazio | S7 |
| `frontend/src/components/WeekNavigator.jsx` | Aceita limites `min` e `max` | S7 |
| `frontend/src/styles/week-grid.css` | Vista de um dia no telemóvel | S8 |

Leitores de `OrganizationSettings` que **não** mudam: `scheduler_fingerprint_service.py`, `snapshot.py`, `grid_version_service.py`, `internship_flow_service.py`, `school_year_reset_service.py` e `foundation_service.py`.
Leem campos nomeados, por isso as colunas novas não lhes chegam. `OrganizationSettingsRead` também não as expõe.
`backend/scripts/privacy.py` apaga a linha inteira de `organization_settings`, e o token vai com ela.

## Data or Request Flow

### Modelo de dados

`organization_settings` ganha duas colunas:

- `public_timetable_enabled boolean NOT NULL DEFAULT false`.
- `public_timetable_token varchar(32) NULL UNIQUE`. É gerado com `secrets.token_urlsafe(16)`: 22 caracteres e 128 bits.

A migração `0010_public_class_timetable` também:

- Cria `app_security.resolve_public_timetable_organization(requested_token text) RETURNS integer`, `STABLE SECURITY DEFINER`, com `search_path` fixo, dono `cronos_auth_definer` e `GRANT EXECUTE` a `cronos_app`, como `resolve_webhook_organization`.
  Devolve o `organization_id` só quando o token coincide e `public_timetable_enabled` é verdadeiro; senão devolve `NULL`.
- Substitui `app_security.deactivate_organization` para também pôr `public_timetable_enabled = false`.

### Contrato HTTP de administração

Todas as rotas exigem `AdminActor`. Seguem o padrão de `/school/settings/schedule-priorities`.

| Rota | Pedido | Resposta |
| :--- | :--- | :--- |
| `GET /api/v1/school/settings/public-timetable` | — | `{enabled, token}`; `token` é `null` até à primeira ativação |
| `PUT /api/v1/school/settings/public-timetable` | `{enabled: bool}` | `{enabled, token}`. Ligar sem token gera um. Desligar mantém o token. |
| `POST /api/v1/school/settings/public-timetable/regenerate` | — | `{enabled, token}` com um token novo; funciona ligado ou desligado |

Estas escritas não chamam `record_scheduler_change`. O interruptor não é estado do motor (R10).

### Contrato HTTP público

Sem autenticação. Router próprio com o prefixo `/public/timetables`.

| Rota | Resposta |
| :--- | :--- |
| `GET /api/v1/public/timetables/{token}` | `{school_name, start_date, end_date, has_schedule, classes: [{id, name}], timeslots: [{day_of_week, start_time, end_time}], publish_by_periods_enabled, published_until}` |
| `GET /api/v1/public/timetables/{token}/week?class_id=&week_start=` | `[{date, day_of_week, start_time, end_time, subject_id, subject_name, room_name, status}]`; numa aula de grupo, `subject_id` é `null`, `subject_name` é `"Aula de grupo"` e acresce `group_lesson: true` |

- `start_date` e `end_date` vêm do `SchedulerSchoolYear` ativo. Sem ano ativo, `has_schedule` é falso e as datas são `null`.
- `has_schedule` é verdadeiro quando o ano ativo tem uma versão `ACTIVE`.
- `classes` são as turmas com `is_archived = false`, ordenadas por nome.
- `timeslots` são os blocos distintos das grelhas dos edifícios com grelha própria, ordenados por dia e hora (F3-R26). A grelha usa-os como `baseTimeslots`, por isso um dia sem aulas continua a aparecer.
- `status` vale `SCHEDULED` ou `CANCELLED`. `room_name` pode ser `null` num bloco de substituição sem sala.
- Com **Publicar por períodos** ligado, `published_until` é o último dia publicado e a semana exclui os dias posteriores. Sem dia publicado, a semana devolve `[]`.

### Fluxo de um pedido público

1. O endpoint chama `resolve_public_timetable_organization(token)`. `NULL` devolve `404 public_timetable_unavailable`.
2. O serviço chama `set_async_tenant_context` com esse `organization_id`. Daqui em diante a RLS limita tudo a essa escola.
3. A semana chama `operations.week_schedule(..., class_id=..., teacher_id=None, proposal_id=None)`. `None` (sem versão ativa) passa a `[]`.
4. O serviço corta os dias depois de `published_until` quando **Publicar por períodos** está ligado.
5. `public_timetable.public_week_slots(slots)` constrói dicionários novos só com os campos permitidos e calcula `status`.

### Regra de estado (D07, D08)

| Origem em `week_schedule` | `status` | Disciplina mostrada |
| :--- | :--- | :--- |
| `block_source == "operational"` (substituto planeado ou concluído) | `SCHEDULED` | A do substituto |
| `block_source == "group"` (aula de grupo) | `SCHEDULED` | "Aula de grupo" |
| Aula planeada com `occurrence_status` `GAP` ou `SUBSTITUTED` (sem bloco ativo) | `CANCELLED` | A original |
| Qualquer outra aula planeada: sem registo, pendente, `GIVEN`, `REVOKED`, submetida ou rejeitada | `SCHEDULED` | A original |

Uma aula planeada com `SUBSTITUTED` só chega à projeção quando o bloco do substituto não está ativo, por exemplo uma turma ausente numa substituição conjunta.
As aulas de grupo não têm disciplina: a projeção devolve `subject_id: null`, `subject_name: "Aula de grupo"` e `group_lesson: true`.

### Interface

- **/config → "Horário público":** um interruptor "Mostrar o horário das turmas num link público". Ligado, mostra o link completo, o botão "Copiar link" e o botão "Gerar novo link".
  "Gerar novo link" abre o `ConfirmationModal`: "O link atual deixa de funcionar. Quem o tiver guardado precisa do novo link."
- **/horario/{token}:** título com o nome da escola, um `<select>` nativo de turmas, o `WeekNavigator` limitado ao ano letivo e a `WeekGrid` sem ações.
  A célula mostra a disciplina e a sala. `CANCELLED` mostra a etiqueta "Sem aula" com o estilo de falta já existente.
  Com **Publicar por períodos** ligado, a página mostra *"Publicado até \<data\>"* e esconde os dias seguintes.
  A página renderiza `<meta name="robots" content="noindex, nofollow">`; o React 19 coloca-o no `<head>`.
- **Telemóvel (largura < 768 px):** uma fila de botões de dia (Seg a Sex) acima da grelha. A página passa à `WeekGrid` só as aulas e as linhas do dia escolhido.

## Contracts and Invariants

### Identificadores

| Campo | Aponta para |
| :--- | :--- |
| `token` (caminho) | `organization_settings.public_timetable_token` |
| `class_id` (consulta) | `class.id` da escola do token |
| `classes[].id` | `class.id` |
| `subject_id` | `subject.id`; num bloco de substituição, a disciplina do substituto (`operational_schedule_block.subject_id`) |
| `room_name` | `room.name` |

### Invariantes

- **I01** A resposta pública só contém as chaves listadas no contrato. A projeção constrói dicionários novos; nunca copia nem filtra o dicionário de `week_schedule`.
- **I02** Nenhuma resposta pública contém o nome, o id ou a abreviatura de um professor, nem o módulo, o grupo de alunos, o sumário, as notas, o motivo da falta ou o estado do registo.
- **I03** Toda a leitura pública acontece depois de `set_async_tenant_context` com a escola do token. Nenhuma consulta pública corre sem contexto.
- **I04** Um token desconhecido, um link desligado, um token antigo e uma escola desativada dão a mesma resposta: `404`, código `public_timetable_unavailable`, a mesma mensagem.
- **I05** Ligar, desligar e gerar um link novo não criam `SchedulerStateVersionEvent` e não deixam desatualizada uma proposta pendente.
- **I06** O link público nunca lê uma proposta: chama `week_schedule` sem `proposal_id`.
- **I07** Os dois endpoints públicos têm o limite explícito `300/minute` por IP, e não o limite padrão de 50 por hora. Uma escola inteira pode partilhar o mesmo IP.
- **I08** `/horario/{token}` responde com `X-Robots-Tag: noindex, nofollow` no worker e no nginx. O `robots.txt` não bloqueia a rota, para que o motor de busca possa ler o noindex.

## States and Transitions

| Estado | `enabled` | `token` | Link |
| :--- | :--- | :--- | :--- |
| Nunca ligado | falso | `null` | Indisponível |
| Ligado | verdadeiro | valor | Funciona |
| Desligado | falso | valor | Indisponível; volta a funcionar ao ligar |

"Gerar novo link" troca o token em qualquer estado. A desativação da escola passa para "Desligado".

## Failure Modes

| Situação | Resposta | Mensagem visível |
| :--- | :--- | :--- |
| Token desconhecido, desligado, antigo ou escola desativada | `404 public_timetable_unavailable` | "Este link não está disponível." |
| `class_id` de outra escola, arquivado ou inexistente | `404 public_class_not_found` | "Esta turma não existe neste horário." |
| `week_start` ou `class_id` em falta ou inválido | `422` (validação do FastAPI) | Mensagem genérica de erro |
| Sem versão ativa | `200`, `has_schedule: false`, semana `[]` | "O horário ainda não está disponível." |
| Limite de pedidos excedido | `429` | Mensagem genérica de limite já existente |
| Escola sem `organization_settings` (administração) | `404 settings_not_found` | A mensagem já existente |
| Professor ou anónimo na administração | `403` ou `401` | As mensagens já existentes |

## Cenários de risco

| ID | Perigo | Cenário (teste que falha primeiro) | Resultado exato esperado | Ficheiro de teste |
| :--- | :--- | :--- | :--- | :--- |
| R01 | Isolamento | Token da escola A com o `class_id` de uma turma da escola B | `404 public_class_not_found`; nenhuma aula da escola B na resposta | `backend/tests/integration/committed/test_public_timetable_api.py` |
| R02 | Privacidade | Semana com aula, substituição e falta | Cada item tem exatamente as 8 chaves do contrato (mais `group_lesson: true` numa aula de grupo); o corpo JSON não contém o nome de nenhum professor | `backend/tests/unit/test_public_timetable_projection.py` e `test_public_timetable_api.py` |
| R03 | Estado vazio | Escola com `enabled = false` e token definido | Os dois endpoints públicos devolvem `404 public_timetable_unavailable`, com o mesmo corpo de um token inventado | `test_public_timetable_api.py` |
| R04 | Reversão | Gerar um novo link | O token antigo devolve `404`; o novo devolve `200`; os dois têm 22 caracteres e são diferentes | `backend/tests/integration/committed/test_public_timetable_settings_api.py` |
| R05 | Reversão | Ligar, desligar e voltar a ligar | O token depois de voltar a ligar é igual ao primeiro | `test_public_timetable_settings_api.py` |
| R06 | Estado inicial | Escola nova lê a configuração | `{enabled: false, token: null}`; o primeiro `PUT {enabled: true}` devolve um token de 22 caracteres | `test_public_timetable_settings_api.py` |
| R07 | Seleção de versão | Proposta pendente que muda uma aula da turma | A semana pública mostra a aula da versão ativa; depois de aprovar a proposta, mostra a aula nova | `test_public_timetable_api.py` |
| R08 | Estado da aula | Uma aula com `GAP`, uma com falta pendente, uma substituída | `GAP` → `CANCELLED` com a disciplina original; pendente → `SCHEDULED`; substituída → um só item `SCHEDULED` com a disciplina do substituto | `test_public_timetable_projection.py` e `test_public_timetable_api.py` |
| R09 | Estado vazio | Escola ligada sem versão ativa | `has_schedule == false`; a semana devolve `[]` com `200` | `test_public_timetable_api.py` |
| R10 | Leitores do motor | Ligar e gerar link novo com uma proposta pendente | O número de `SchedulerStateVersionEvent` não muda; a proposta continua aprovável | `test_public_timetable_settings_api.py` |
| R11 | Permissões | Professor faz `PUT`; anónimo faz `GET` de administração | `403` e `401`; nada muda | `test_public_timetable_settings_api.py` |
| R12 | Isolamento | `deactivate_organization` sobre uma escola ligada | `resolve_public_timetable_organization` devolve `NULL`; `enabled` fica falso | `backend/tests/contracts/test_rls_database_policies.py` |
| R13 | Limite | Com o limitador ligado, 60 pedidos seguidos do mesmo IP à semana pública | Os 60 devolvem `200` | `test_public_timetable_api.py` (fixture `enabled_rate_limiter`) |
| R14 | Indexação | O worker recebe `GET /horario/{token}` e `GET /` | O primeiro serve a app com `X-Robots-Tag: noindex, nofollow`; o segundo não tem o cabeçalho | `frontend/scripts/edge-worker.test.mjs` |
| R15 | Interface | A página recebe uma aula `CANCELLED` e uma `SCHEDULED` | A célula cancelada mostra "Sem aula"; nenhuma célula mostra "Registar" nem um nome de professor | `frontend/src/test/PublicTimetable.test.jsx` |
| R16 | Limites de data | A semana atual é a última do ano letivo | O botão "Próxima semana" fica desativado; "Semana anterior" continua ativo | `PublicTimetable.test.jsx` |
| R17 | Telemóvel | Largura 375 px numa quarta-feira | A grelha mostra só a coluna de quarta; carregar em "Seg" mostra só segunda | `PublicTimetable.test.jsx` |
| R18 | Reversão (UI) | Cancelar a confirmação de "Gerar novo link" | Nenhum pedido `POST .../regenerate`; o link mostrado não muda | `frontend/src/test/SchoolConfigPublicTimetable.test.jsx` |

O perigo "Escrita múltipla" não se aplica: cada escrita muda uma linha. "Histórico" não se aplica: a página só lê.

## Coexistência

- Nenhum pull request aberto toca nos ficheiros do inventário. Os pull requests abertos são do Dependabot e specs antigas em documentação.
- A migração nova é `0010_public_class_timetable`, depois de `0009_lesson_approval`. Confirme antes de criar a migração que nenhum ramo entrou em `main` com outra `0010`.
- `organization_settings` e `models.py` são ficheiros quentes. Ficam todos no S1.

## Verification Procedure

| PR | Prova local antes do pull request |
| :--- | :--- |
| PR 1 (backend) | `integration`, que inclui `test_rls_database_policies.py` e os testes de isolamento; depois as verificações de deriva e auditoria da migração. Ver [Verification by change type](../00_getting_started/COMMAND_REFERENCE.md#verification-by-change-type). |
| PR 2 (frontend) | `fast --scope frontend -- <ficheiro>` por slice, `npm run verify:checks`, `npm run test:scripts` (worker) e `e2e --changed`. |

Depois do merge do PR 2, reconstrua a stack local a partir da worktree, ligue o link numa escola de teste e abra-o numa janela anónima.
Confirme o cabeçalho `X-Robots-Tag` na resposta de `/horario/{token}`.

## Source Map

- Semana existente: `backend/app/scheduler/infrastructure/operations.py` (`week_schedule`, `active_year_and_version`).
- Resolução de escola sem login: `backend/app/api/deps.py`; `backend/alembic/versions/0001_scheduler_v1_baseline.py` (`resolve_webhook_organization`, `deactivate_organization`).
- Padrão de definição de escola: `backend/app/api/v1/endpoints/org_settings.py` (`schedule-priorities`); `backend/app/services/settings_service.py`.
- Pedido sem login no frontend: `frontend/src/features/contact/data.js`.
- Grelha: `frontend/src/components/WeekGrid.jsx`; `frontend/src/utils/weekGridModel.js`.
- Rotas e cabeçalhos: `frontend/public/_worker.js`; `frontend/nginx.conf`; `frontend/public/robots.txt`.

## Related Documents

- [WBS — Horário público das turmas](PUBLIC_CLASS_TIMETABLE_WBS.md)
- [School Configuration](SCHOOL_CONFIGURATION.md)
- [Occurrences and Substitutions](../04_operational_features/OCCURRENCES_AND_SUBSTITUTIONS.md)
- [Security and Tenant Isolation](../08_security_quality/SECURITY_AND_TENANT_ISOLATION.md)
- [Routes and Permissions](../06_frontend_ux/ROUTES_AND_PERMISSIONS.md)
- [API Reference](../05_backend_api/API_REFERENCE.md)
