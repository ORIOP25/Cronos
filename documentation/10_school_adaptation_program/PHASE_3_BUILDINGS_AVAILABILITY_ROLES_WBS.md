# WBS — Fase 3, Edifícios, disponibilidade e cargos

## Purpose

Decompõe [PHASE_3_BUILDINGS_AVAILABILITY_ROLES.md](PHASE_3_BUILDINGS_AVAILABILITY_ROLES.md) em slices. As decisões `F3-D`, os invariantes `F3-I` e os riscos `F3-R01` a `F3-R20` vivem nesse documento.
Este WBS:

- confirma a passagem da fase 2;
- trata os dois riscos abertos dessa fase (`W01`, `W02`);
- acrescenta o que a leitura do código obrigou a decidir (`W03` a `W26`);
- regista os contratos novos, o inventário em falta e os riscos `F3-R21` a `F3-R35`.

**Base:** `main` em `002e8d04`, última migração `0016_partial_schedule_and_deadline_auth`. Sem PRs abertos em conflito: apenas Dependabot e o doc antigo #142.

**Passagem da fase 2 confirmada no código (`002e8d04`):**

- `C05`: `OUTCOME_PARTIAL` (`scheduler/domain/results.py`), `CandidateSchedule.unplaced` (`domain/candidate.py`) e `allow_partial=True` no worker (`scheduler_v1_worker.py`).
- Tabelas `scheduler_version_unplaced_v1` e `scheduler_class_deadline_authorization` (`scheduler/infrastructure/models.py`).
- `/api/v1/scheduler/deadline-authorizations` e `GET /api/v1/progression` (`scheduler/domain/progression.py`, causa `MODULE_WITHOUT_TEACHER`).
- Riscos abertos lidos no código:
  - `snapshot._load_assignments` e `_build_assignments` não filtram professores inativos.
  - `preflight_service.py` marca esses módulos com `INVALID_TEACHER_ASSIGNMENT` `BLOCKER`, e `/schedules` desliga **Gerar** quando a pré-validação está `BLOCKED`. O endpoint de geração não corre a pré-validação: a aceitação da fase 2 chamou `enqueue_generation` diretamente.
  - Salas de um tipo diferente de Normal dão `NO_ELIGIBLE_ROOM` `BLOCKER`; a aceitação trocou-lhes o tipo à mão.

## Intended Reader

O orquestrador de cada grupo, os implementadores de cada slice e o revisor independente.

## Prerequisites

O sim do responsável às propostas `(T)` de [PHASE_3_BUILDINGS_AVAILABILITY_ROLES.md](PHASE_3_BUILDINGS_AVAILABILITY_ROLES.md), às decisões marcadas com **(vê-se)** e à resposta sobre `W01`.

## Decisões do plano

| ID | Decisão | Razão |
| :--- | :--- | :--- |
| W01 **(vê-se)** | **Pergunta ao responsável; recomendação A.** A: a atribuição de um professor não ativo (`lifecycle_status != active` ou `can_teach` falso) fica no snapshot, porque as aulas passadas e protegidas lhe pertencem. O seu saldo passa a `unplaced` com a causa nova `MODULE_WITHOUT_ACTIVE_TEACHER` e os construtores saltam-na. As aulas futuras editáveis saem na atualização. Com `PlanningSnapshot.inactive_teacher_ids`, por omissão vazio, `validate_candidate` recusa uma aula nova desse professor (`INACTIVE_TEACHER`). Na pré-validação, uma quarta expressão separa "inativo" de "não ensina a disciplina": `INVALID_TEACHER_ASSIGNMENT` passa a `WARNING` para o inativo e para o módulo sem professor, que já não tem atribuição (`class_curriculum.py`) e já aparece na Progressão. Continua `BLOCKER` quando o professor não ensina a disciplina. B: fica como hoje, com Gerar bloqueado até a escola atribuir professor, e o servidor passa a recusar também. | A escola piloto tem 85 módulos nesta situação, em 21 das 36 turmas. Com A, gera as outras horas e vê as que faltam (`C05`). A ordem dos módulos só liga os módulos do mesmo professor (`teaching_units.py`). |
| W02 **(vê-se)** | Em `/config`, cada tipo de sala que não seja Normal ganha **Mover salas e disciplinas para…**. `POST /api/v1/room-types/{id}/merge` com `target_id` faz numa transação: muda o tipo das salas e das disciplinas, apaga o tipo vazio e chama `record_scheduler_change`. Normal continua sem mudar de nome nem se apagar (D15 de [Class Home Room](../02_domain_model/CLASS_HOME_ROOM_TECH_SPEC.md)); como origem dá `409 room_type_fixed`. A mensagem de `NO_ELIGIBLE_ROOM` diz o tipo em falta e aponta a ação. `school_acceptance.py` troca `_retype_sala_rooms_to_normal` por este serviço. | Serve qualquer escola cujo ficheiro de salas use outro nome para as salas normais, sem reabrir D15. |
| W03 | As marcas guardam-se em `availability.score`: **Aulas** = 2, **Adicionais** = 0, **Cargos** = 3. Em branco = **sem linha** de um professor com `availability_submitted = true`. `CHECK score IN (0, 2, 3)`; em `class_availability`, `IN (0, 2)`. `teacher.availability_submitted` e `class.availability_submitted` são `NOT NULL DEFAULT false`. Neutro (1) e Impossível (-1) deixam de se guardar. | Mantém inteiros no fio, distingue "sem proposta" de "tudo em branco" e impede que código antigo leia Cargos como Neutro. |
| W04 | A migração `0017` converte segundo F3-D22, em SQL, nas grelhas `ACTIVE` e `PENDING`. Um professor conta como "com Preferencial" se tiver uma linha 2 **ou** uma restrição `teacher_preferred` (`constraint_policy.py`). Neutro nos tempos dessa restrição passa a Aulas. Aplica a mesma regra às turmas. `downgrade`: apaga as linhas da semana 2 e a tabela do almoço antes de repor a `UNIQUE`; 3 passa a 0; as células em branco de quem entregou passam a -1; o Neutro perde-se. | Garante F3-I08 com `extra_preferred`, F3-R07/R08 e F3-R25. |
| W05 | Regra única em `scheduler/domain/availability_marks.py`. `mark_at(submitted, score)` devolve `AULAS`, `ADICIONAIS`, `CARGOS`, `BLANK` ou `FREE`. `alternation_week(day, start)` devolve `((segunda(day) − segunda(start)).days // 7) % 2 + 1`; com `start` nulo dá 1. Todos os leitores usam esta regra. | Hoje a omissão Neutro decide-se em mais de dez sítios. F3-I05 só depende da data. |
| W06 | `_preference_unavailability` recebe os recursos entregues e a semana de cada linha. Num recurso entregue, um período sem linha na semana da data fica proibido; Adicionais e Cargos ficam desfavoráveis; Aulas não pesa. A cobertura dos preferidos fica: Aulas mais `extra_preferred`. `availability_priority` conta Aulas e Adicionais. | Liga as marcas sem tocar na pesquisa. Quem não entregou continua elegível em todas as horas (F3-R09). |
| W07 **(vê-se)** | Alternância: `teacher.availability_alternation_start` (nulo = sem alternância) e `availability.week` (1 ou 2, por omissão 1), com `UNIQUE (organization_id, teacher_id, timeslot_id, week)`. A grelha do professor mostra **Alterna de 15 em 15 dias**, a data de início e os separadores Semana 1 e Semana 2. Gerar ou exportar não muda a data (F3-D28). | F3-D27 a D30, F3-R11/R12. |
| W08 **(vê-se)** | Almoço do professor: `teacher_lunch_preference (organization_id, teacher_id, weekday, week, start_time)`, com `UNIQUE` nos quatro primeiros. Dura o mínimo da regra de almoço da escola e não se aplica com essa regra desligada. Nesse dia, o intervalo fica proibido e `_check_lunch` não aplica ao professor a janela da escola. A grelha mostra **Almoço** por dia. O edifício do almoço fica para a fase 4. | F3-D20 reutilizando a indisponibilidade. |
| W09 **(vê-se)** | **Dia completo** é um botão: marca Aulas em todos os tempos desse dia, nessa grelha e nessa semana (F3-D21). | Não é uma marca nova. |
| W10 | No CSV de disponibilidade, a marca aceita `Aulas`, `Adicionais` e `Cargos` (Cargos só para professores); uma célula em falta fica em branco. Colunas opcionais: `semana` (exige alternância ligada) e, a partir do `S11`, `edificio` (código; obrigatória com mais de um edifício). Os nomes antigos dão erro sem escrever nada, com a correspondência: Preferencial → Aulas, Evitar → Adicionais, Impossível → deixar em branco, Neutro → Aulas ou Adicionais. Importar marca o professor como entregue. | F3-D24, mantendo o tudo-ou-nada de [Teacher Availability Import](../02_domain_model/TEACHER_AVAILABILITY_IMPORT_TECH_SPEC.md). |
| W11 **(vê-se)** | Avisos da pré-validação que não bloqueiam (F3-D26): `TEACHER_WITHOUT_AVAILABILITY` (professor ativo com módulos e sem proposta); `TEACHER_AVAILABILITY_SHORT` (Aulas mais Adicionais por semana, média das semanas 1 e 2, abaixo do ritmo semanal de `compute_progression`); e, a partir do `S10`, `TEACHER_NO_MARKS_IN_BUILDING` (professor entregue com módulos numa turma de um edifício onde não marcou nada). | Reutiliza o ritmo da fase 2 e torna visível o efeito de `W25`. |
| W12 | Edifícios (`C06`): `school_building (id, organization_id, name, code, has_own_grid, sort_order)`, com `UNIQUE (organization_id, code)` e `UNIQUE (organization_id, name)`. A migração `0018` cria por escola um "Edifício 1" com o código `E1`, e põe `building_id NOT NULL` em `grid_version`, `room` e `class`. A unicidade das versões `ACTIVE` e `PENDING` passa a ser por edifício. `organization_grid_settings.travel_minutes` nasce com 30. O `downgrade` recusa se alguma escola tiver mais de um edifício. | F3-D01 a D03. Com um só edifício nada muda (`I02`). |
| W13 | `class_building_day (organization_id, class_id, building_id, weekday, valid_from, valid_until)`. O serviço recusa intervalos sobrepostos para a mesma turma e dia da semana. O edifício de uma turma numa data é a linha que vale nessa data, ou então `class.building_id`. | F3-D08, D09, D16: a mudança é do dia inteiro. |
| W14 | Grelha por edifício: `resolve_grid`, `get_active_grid_version`, `ensure_active_grid_version`, `preflight_grid_regeneration`, `apply_grid_regeneration`, `propose_grid_change` e `save_and_regenerate_grid` recebem `building_id`, por omissão o primeiro edifício. `timeslots.py` e `org_settings.py` aceitam `building_id` opcional. Um edifício com `has_own_grid = false` não tem versões. | Os endpoints atuais continuam a funcionar; mudar uma grelha não toca nas outras (F3-R16). |
| W15 | Leem todos os tempos da escola e passam a ler a grelha do edifício da turma na data: `occurrences._timeslot_ids`, `operations.week_schedule`, `internship_flow_service`, `school_readiness_service`, `public_timetable_service` e `snapshot._load_operational_reservations`. Chamam `resolve_grid` sem edifício e passam a recebê-lo: `availability_matrix_service`, `class_availability_service` e `bulk_import_service`. | Com dois edifícios, o mesmo dia e hora podem existir nas duas grelhas (F3-D19). |
| W16 | `Period` ganha `building_id: int \| None = None`. `PlanningSnapshot` ganha `class_building_on(class_id, day)`, `room_building`, `building_grid` e `travel_minutes`. Os períodos de uma atribuição numa data são os da grelha do edifício da turma nessa data; se esse edifício não tiver grelha, os da grelha de `class.building_id`. Uma aula conjunta só conta nas datas em que as turmas estão no mesmo edifício (F3-D11). Com `building_id` nulo, tudo fica como hoje. | `C06` no motor e F3-I08. |
| W17 | `C07`: `capacity.rooms_for(assignment, period)` = `eligible_room_ids` ∩ salas do edifício da turma na data. Substitui a leitura direta de `eligible_room_ids` em `candidate_validation.py`, `constructive.open_rooms`, `recovery_construction.free_rooms`, `room_assignment._choose_rooms`, `placement_model.py` (`rooms_of`), `annual_model.py`, `home_rooms.py` e `priority_value.py`. | F3-I01 e F3-R05 num só sítio. |
| W18 | Viagem, em `scheduler/domain/travel.py`, por professor e data, com as aulas ordenadas: (a) no máximo uma troca de edifício; (b) entre o fim de uma aula e o início da seguinte noutro edifício, pelo menos `travel_minutes`; (c) com a regra de almoço ligada, a viagem conta como ocupada para `_check_lunch` (F3-R03). O validador recusa com `TRAVEL_VIOLATION`. Os construtores e `class_day_compaction._feasible` chamam as mesmas funções. `placement_model` proíbe: os pares de (b); qualquer trio com edifício(x) ≠ edifício(y) ≠ edifício(z), porque podem existir três edifícios; e, por prudência, uma troca dentro da janela de almoço com folga menor do que viagem mais almoço. A causa das horas de fora é `TRAVEL_BETWEEN_BUILDINGS`. `_substitute_exclusions` exclui com a razão `travel` (F3-R20). | Regra obrigatória nos quatro caminhos (F3-D15). O modelo exato pode ser mais restrito do que o validador, nunca menos. |
| W19 | Entram no `generation_input_snapshot` e chamam `record_scheduler_change` (`FUTURE_IMPACTING`): edifícios; `building_id` de grelhas, salas e turmas; `class_building_day`; `travel_minutes`; `availability_submitted`; `week`; data de alternância; almoço do professor; cargos; reuniões; parâmetros dos cargos. `resource_removal.py` impede apagar um edifício com turmas, salas ou aulas futuras (F3-D07). Mudar uma turma de edifício só mexe no futuro (F3-R18). | Cada mudança invalida as propostas pendentes. |
| W20 **(vê-se)** | Com um só edifício, a palavra não aparece (F3-D04), exceto em **Criar edifício** na secção da grelha em `/config`. Com dois ou mais aparecem: separadores por edifício na grelha da escola e na disponibilidade; coluna Edifício em Salas e na página da turma, com os dias noutro edifício; edifício de cada aula no horário do professor. | Escolas atuais veem o mesmo ecrã. |
| W21 | Cargos: `school_role_type` nasce com Direção de turma, Direção de curso, Direção e Outros. `teacher_role (teacher_id, role_type_id, annual_minutes, protected, class_id, course_id)`; `teacher_role_slot (teacher_role_id, timeslot_id, week)` para os protegidos. Em `organization_grid_settings`: `role_weeks_per_year` (40) e `role_margin_percent` (50). `class.director_teacher_id` e `course.director_teacher_id` são nulos, com `ON DELETE SET NULL`. Reuniões: `school_meeting (date, start_time, end_time, building_id, role_type_id, participant_mode ALL \| LISTED \| ALL_EXCEPT)` e `school_meeting_teacher`. | F3-D31 a D39 com o mínimo de tabelas. |
| W22 | Por professor e semana ISO, minutos por semana = minutos anuais ÷ `role_weeks_per_year`. Num cargo não protegido, a parte que não cede = semanal × (1 − margem), arredondada para cima ao minuto, menos os minutos das reuniões dessa semana que contam para esse tipo (mínimo 0). Os tempos protegidos e as reuniões ficam proibidos. Minutos disponíveis = união, entre edifícios, dos minutos dos períodos da semana que não estão proibidos ao professor. Aulas da semana ≤ disponíveis − parte que não cede (F3-I07). O validador recusa com `ROLE_CAPACITY`; construtores e `annual_model` respeitam o limite; `placement_model` usa uma restrição linear por professor e semana; `_substitute_exclusions` exclui com as razões `role` e `meeting`. Sem cargos não há limite. | F3-D32 a D37, F3-R13 a R15. No F3-R13: 60 minutos que não cedem, 19 h de aulas. |
| W23 **(vê-se)** | No horário do professor, os cargos calculam-se na leitura (F3-D35): depois das aulas, ocupam as células Cargos livres e depois as outras livres, até às horas da semana. Os protegidos mostram os seus tempos e as reuniões a sua data. Criar uma reunião sobre aulas publicadas mostra as aulas afetadas e pede confirmação, como `internship_flow_service.py`. A turma e o curso ganham **Diretor**. | Sem tabela de reservas. |
| W24 **(vê-se)** | A importação da DSD (`school_plan_policy.py`) lê, pelo cabeçalho, as colunas DT, DC e Outros como horas anuais não protegidas desses tipos, substituindo as importadas antes. A importação de propostas lê a última proposta entregue de cada professor; com duas da mesma data, a pré-visualização pergunta qual. O código do edifício de cada célula é `school_building.code` e o tempo é a posição na grelha desse edifício. "Dia completo" marca Aulas nesse dia e edifício; o modo total marca Aulas em todos os tempos dos edifícios com grelha. É tudo ou nada, com pré-visualização. | F3-D25, D26, D39, D40, sem dados da escola no código (`I06`). |
| W25 **(vê-se)** | Ao propor uma grelha nova num edifício, os tempos que não se copiam (`grid_change_service.py` só copia EXACT e COPY) recebem a marca que hoje valeria Neutro: Adicionais para quem tem Aulas, Aulas para os outros. Um edifício novo começa em branco para quem entregou (F3-D19), com o aviso `TEACHER_NO_MARKS_IN_BUILDING`. | Mudar a grelha não bloqueia professores em silêncio. |
| W26 | Isolamento (`I05`): todas as tabelas novas têm `organization_id`, RLS forçado e FKs compostas `(organization_id, …)`, como a `0016`, e entram em `PRIVACY_TABLES`. `test_tenant_isolation_complete.py` cobre cada uma. Cada slice que muda a validação sobe `VALIDATOR_VERSION` (hoje `v8`). | F3-R17 para todas as tabelas; propostas antigas ficam velhas, nunca aceites por engano. |

## Contratos novos

| Nome | Sentido |
| :--- | :--- |
| `C06`: `school_building` + `building_id` | Cada grelha, sala e turma pertence a um edifício (migração `0018`); `Period.building_id` e `PlanningSnapshot.class_building_on` no motor. |
| `C07`: `capacity.rooms_for` | As salas possíveis dependem da data. |
| `scheduler/domain/availability_marks.py`, `travel.py`, `role_capacity.py` | Regras puras da omissão e da semana, da viagem e da capacidade dos cargos. |
| Causas e violações | `MODULE_WITHOUT_ACTIVE_TEACHER`, `TRAVEL_BETWEEN_BUILDINGS`; `INACTIVE_TEACHER`, `TRAVEL_VIOLATION`, `ROLE_CAPACITY`. Cada uma ganha nome em `GenerationStatusPanel.jsx` no slice que a cria. |
| API | `/api/v1/buildings` (CRUD), `/api/v1/classes/{id}/building-days`, `POST /api/v1/room-types/{id}/merge`, `/api/v1/role-types`, `/api/v1/teachers/{id}/roles`, `/api/v1/meetings` (pré-visualização e confirmação), `/api/v1/imports/availability-proposals/validate` e `/commit`. |

## Inventário acrescentado

Confirmado em `002e8d04`. Ficheiros que faltam no inventário da fase:

| Ficheiro | Porque muda | Slice |
| :--- | :--- | :--- |
| `services/preflight_service.py` | `W01`, `W11`, sala possível por edifício e dia | S3, S5, S10 |
| `scheduler/domain/class_curriculum.py`, `teaching_units.py` (só leitura), `constraint_policy.py` | `W01`, `W04` | S1, S5 |
| `services/progression_service.py`, `school_readiness_service.py`, `grid_change_service.py` | `W05`, `W25` | S3, S9 |
| `scheduler/infrastructure/annual_model.py`, `scheduler/domain/home_rooms.py`, `priority_value.py` | `W17`, `W22` | S8, S15 |
| `services/course_service.py`, `school_plan_writer.py`, `scripts/school_acceptance.py` e as fábricas de teste que criam `Class`, `Room` ou `GridVersion` | `building_id NOT NULL` | S6 |
| `services/room_type_service.py`, `endpoints/room_types.py` | `W02` | S13 |
| `backend/scripts/privacy.py`, `tests/integration/committed/test_tenant_isolation_complete.py` | `W26` | S1, S6, S14 |
| Frontend: `GenerationStatusPanel.jsx`, `SchedulePrioritiesSection.jsx`, `ClassDetails.jsx`, `tutorialContent.js`, `tutorialApiAdapter.js`; site público: `workflow.js`, `home.js`, `TeacherWorkflowSection.jsx` | Nomes das marcas e causas | S4, S5, S12 |

## Riscos novos

| ID | Perigo | Cenário (teste que falha primeiro) | Resultado exato esperado |
| :--- | :--- | :--- | :--- |
| F3-R21 | Professor inativo | Turma com 3 módulos, 1 deles de um professor inativo | `PARTIAL`; o saldo desse módulo fica por colocar com `MODULE_WITHOUT_ACTIVE_TEACHER`; a pré-validação não fica `BLOCKED` |
| F3-R22 | Inativo com aulas | O mesmo professor tem aulas passadas, protegidas e futuras editáveis | Passadas e protegidas ficam; as editáveis saem e passam a por colocar |
| F3-R23 | Juntar tipos | Tipo "Sala" com 3 salas e 2 disciplinas, movido para Normal | Tudo fica Normal, o tipo desaparece, `NO_ELIGIBLE_ROOM` some, a proposta pendente fica velha |
| F3-R24 | Normal fixo | Mover Normal para outro tipo | `409 room_type_fixed`; nada muda |
| F3-R25 | Conversão extrema | Professor com Impossível em todos os tempos | Entregue, sem linhas, inelegível em todas as horas, como antes |
| F3-R26 | Tempos iguais | Dois edifícios com segunda às 09:00 nas duas grelhas | Substituições, semana, horário público e reservas mostram o tempo certo de cada turma |
| F3-R27 | Local exterior | Turma às quartas num edifício sem grelha | Horas da grelha de `class.building_id`, salas do local exterior, viagem contada |
| F3-R28 | Almoço do professor | Almoço à terça às 13:30, almoço da escola de 60 minutos | Nenhuma aula entre as 13:30 e as 14:30 à terça; nos outros dias vale a janela da escola |
| F3-R29 | CSV antigo | Ficheiro com `Preferencial` e `Impossível` | Erro por linha com a marca nova; nada é escrito |
| F3-R30 | Propostas repetidas | Duas propostas entregues com a mesma data | A pré-visualização pergunta qual; nada é escrito antes |
| F3-R31 | Reunião e cargo | Direção de turma 80 h, margem 50%, reunião de 60 minutos que conta para esse cargo nessa semana | Parte que não cede nessa semana = 0, sem contar duas vezes |
| F3-R32 | Diretor apagado | Remover o professor diretor de uma turma | `director_teacher_id` fica nulo; a turma mantém-se |
| F3-R33 | Nada muda (inclui F3-R19) | `integration`: fixture de `lab/` com Preferencial, Neutro, Evitar, Impossível e uma restrição `teacher_preferred`, de `0016` a `0018` | Mesmo digest do candidato (F3-I08) |
| F3-R34 | Escala | Forma da escola piloto, 2 edifícios, 7 professores nos dois, cerca de 1 050 h por turma | Resultado registado; pico do worker ≤ 1 GiB |
| F3-R35 | Grelha nova | Professor entregue; propor no seu edifício uma grelha com um tempo novo | O tempo novo tem a marca que valeria Neutro; o professor continua elegível como antes |

## Slices

Caminhos relativos a `backend/app/`, `backend/tests/` e `frontend/src/`. Testes novos de base de dados em `integration/committed/`. Cada slice atualiza o guia da sua área quando muda um contrato.

| ID | Grupo | Comportamento | Write set | Teste primeiro | Prova | Depende | Tam. |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| S1 | 1 | Migração `0017`: marcas, entregue, semana, alternância, almoço do professor e conversão (`W03`, `W04`, `W07`, `W08`); regra `W05` | `models.py`, `schemas.py`, migração `0017_availability_marks.py`, `scheduler/domain/availability_marks.py`, `scripts/privacy.py`, `test_tenant_isolation_complete.py` | R07, R08, R25, R33 em `test_availability_marks_migration.py`; `unit/test_availability_marks.py` | `integration -- -k availability_marks` + auditoria de migrações | — | M |
| S2 | 1 | `[MOTOR]` Marcas, omissão, alternância e almoço no motor e nas substituições (`W06`, `W08`) | `scheduler/infrastructure/snapshot.py`, `domain/availability_priority.py`, `candidate.py`, `teacher_presence.py`, `candidate_validation.py`, `infrastructure/occurrences.py`, `services/scheduler_fingerprint_service.py` | R09–R12, R28 em `unit/test_scheduler_availability_marks_v1.py` | `fast --scope backend -- -k "scheduler and (availability or lunch)"` | S1 | M |
| S3 | 1 | Serviços, API, CSV e avisos com as marcas novas (`W05`, `W10`, `W11`) | `services/availability_matrix_service.py`, `class_availability_service.py`, `teacher_service.py`, `member_service.py`, `bulk_import_policy.py`, `bulk_import_service.py`, `progression_service.py`, `school_readiness_service.py`, `preflight_service.py`, `endpoints/teachers.py`, `classes.py` | R29, D26 em `test_availability_marks_api.py` | `integration -- -k "availability or bulk_import or preflight"` | S1 | M |
| S4 | 1 | Ecrãs das marcas: vocabulário, Dia completo, alternância, almoço (`W07` a `W09`) | Interface das marcas da fase + linha de frontend do inventário acima, `e2e/availability/marks.spec.js`, guias de disponibilidade | `AvailabilityGrid.test.jsx`, `TeacherAvailabilityModal.test.jsx` | `npm run verify:checks` | S3 | M |
| S5 | 2 | `[MOTOR]` `W01`: atribuições de professor inativo por colocar; aviso em vez de bloqueio | `scheduler/infrastructure/snapshot.py`, `domain/candidate.py`, `candidate_validation.py`, `diagnostics.py`, `services/preflight_service.py`, `GenerationStatusPanel.jsx` | R21, R22 em `unit/test_scheduler_inactive_teacher_v1.py`, `test_preflight_inactive_teacher.py` | `fast --scope backend -- -k inactive_teacher` + `integration -- -k "inactive_teacher or preflight"` | Grupo 1 | S |
| S6 | 2 | Migração `0018`, CRUD de edifícios e dias da turma; todos os criadores e fábricas passam `building_id` (`W12`, `W13`, `W19`, `W26`) | `models.py`, `schemas.py`, migração `0018_school_buildings.py`, `scripts/privacy.py`, `services/building_service.py`, `endpoints/buildings.py`, `api/api.py`, `class_service.py`, `room_service.py`, `course_service.py`, `foundation_service.py`, `school_plan_writer.py`, `resource_removal.py`, `scripts/school_acceptance.py`, fábricas de teste | R17, R18 (dados) em `test_school_buildings.py` | `integration` completo + auditoria de migrações | Grupo 1 | M |
| S7 | 2 | `[MOTOR]` Domínio e validador: períodos por edifício, salas por data, viagem, conjuntas (`W16` a `W18`) | `scheduler/domain/calendar.py`, `candidate.py`, `capacity.py`, `travel.py`, `candidate_validation.py`, `diagnostics.py`, `serialization.py` | R01–R06, R27 em `unit/test_scheduler_buildings_validation_v1.py` | `fast --scope backend -- -k "scheduler and (building or travel)"` | S5 | M |
| S8 | 2 | `[MOTOR]` Os construtores e os modelos respeitam edifícios, salas por data e viagem | `scheduler/infrastructure/constructive.py`, `recovery_construction.py`, `placement_model.py`, `annual_model.py`, `class_day_compaction.py`, `room_assignment.py`, `domain/home_rooms.py`, `domain/priority_value.py` | R01–R06 por construção em `unit/test_scheduler_buildings_construction_v1.py` | `fast --scope backend -- -k scheduler` | S7 | M |
| S9 | 3 | Grelha por edifício e marcas na grelha nova (`W14`, `W25`) | `services/grid_version_service.py`, `timeslot_service.py`, `grid_change_service.py`, `settings_service.py`, `endpoints/timeslots.py`, `org_settings.py` | R16, R35 em `test_grid_per_building.py` | `integration -- -k "grid or timeslot"` | Grupo 2 | M |
| S10 | 3 | `[MOTOR]` `snapshot.py` carrega edifícios, dias, viagem, grelhas e reservas; fingerprint; pré-validação por edifício; prova de escala | `scheduler/infrastructure/snapshot.py`, `services/scheduler_fingerprint_service.py`, `preflight_service.py`, `scheduler/lab/pilot_shape.py`, `unit/test_scheduler_buildings_scale_v1.py` | R05, R18, R34 em `test_scheduler_buildings_snapshot.py` | `integration -- -k "buildings_snapshot or fingerprint"` + medição local | S9 | M |
| S11 | 3 | Leitores por edifício, disponibilidade por edifício e substituto sem tempo de viagem (`W10`, `W15`, `W18`) | `scheduler/infrastructure/occurrences.py`, `operations.py`, `services/internship_flow_service.py`, `school_readiness_service.py`, `public_timetable_service.py`, `availability_matrix_service.py`, `class_availability_service.py`, `bulk_import_service.py`, `bulk_import_policy.py` | R20, R26 em `test_buildings_readers.py` | `integration -- -k "buildings_readers or occurrence or public_timetable or bulk_import"` | S9 | M |
| S12 | 3 | Ecrãs dos edifícios (`W20`) | `features/schoolConfig/SchoolConfigSections.jsx`, `BreakTimelineModal.jsx`, `features/catalog/data.js`, `components/AvailabilityGrid.jsx`, `pages/Rooms.jsx`, `ClassDetails.jsx`, horário do professor, `GenerationStatusPanel.jsx`, `e2e/config/buildings.spec.js`, `scripts/test-plan.mjs` | `SchoolConfigBuildings.test.jsx` | `npm run verify:checks`; `e2e --project app -- -g "edifício"` | S10, S11 | M |
| S13 | 4 | Mover salas e disciplinas de um tipo para outro (`W02`) | `services/room_type_service.py`, `endpoints/room_types.py`, `schemas.py`, secção de tipos de sala em `SchoolConfigSections.jsx`, `scripts/school_acceptance.py` | R23, R24 em `test_room_type_merge.py` | `integration -- -k room_type`; `npm run verify:checks` | Grupo 3 | S |
| S14 | 4 | Migração `0019`: cargos, reuniões, diretores; colunas de cargos da DSD (`W21`, `W24`, `W26`) | `models.py`, `schemas.py`, migração `0019_roles_meetings_directors.py`, `scripts/privacy.py`, `test_tenant_isolation_complete.py`, `services/school_plan_policy.py`, `school_plan_writer.py`, `resource_removal.py` | R32 e soma das colunas em `test_roles_schema.py`, `unit/test_school_plan_roles.py` | `integration -- -k "roles or school_plan or tenant_isolation"` | S13 | M |
| S15 | 4 | `[MOTOR]` Cargos protegidos, limite semanal e reuniões nos quatro caminhos e nas substituições (`W22`) | `scheduler/domain/role_capacity.py`, `candidate.py`, `candidate_validation.py`, `infrastructure/snapshot.py`, `constructive.py`, `recovery_construction.py`, `placement_model.py`, `annual_model.py`, `occurrences.py`, `services/scheduler_fingerprint_service.py` | R13–R15, R31 em `unit/test_scheduler_roles_v1.py` | `fast --scope backend -- -k "scheduler and role"` | S14 | M |
| S16 | 4 | API de cargos, reuniões (aulas afetadas e confirmação) e diretores | `services/role_service.py`, `meeting_service.py`, `endpoints/roles.py`, `meetings.py`, `api/api.py`, `class_service.py`, `course_service.py`, `scripts/test-plan.mjs` | R15 (dados), R32 em `test_roles_meetings_api.py` | `integration -- -k "roles or meetings"` | S14 | M |
| S17 | 5 | Ecrãs de cargos, reuniões, diretores e cargos no horário do professor (`W23`) | `pages/ClassDetails.jsx`, `CourseDetails.jsx`, página do professor, `features/schoolConfig/`, `features/roles/data.js`, `tutorialApiAdapter.js`, `e2e/roles/roles.spec.js`, `scripts/test-plan.mjs` | `TeacherRoles.test.jsx`, `MeetingForm.test.jsx` | `npm run verify:checks`; `e2e --project app -- -g "cargos"` | Grupo 4 | M |
| S18 | 5 | Importar propostas de disponibilidade (`W24`) | `services/availability_proposal_import.py`, `endpoints/imports.py`, `features/imports/` | R30, dias completos e modo total em `test_availability_proposal_import.py` | `integration -- -k availability_proposal` | Grupo 4 | M |
| S19 | 5 | Aceitação local com dados reais (`--phase 3`), guias, Glossário e nota de passagem | `scripts/school_acceptance.py`, `documentation/02_domain_model/SCHOOL_CONFIGURATION.md`, `03_scheduler_engine/README.md`, `05_backend_api/API_REFERENCE.md`, `06_frontend_ux/ROUTES_AND_PERMISSIONS.md`, `00_getting_started/GLOSSARY.md`, `10_school_adaptation_program/PHASE_3_BUILDINGS_AVAILABILITY_ROLES.md` | `test_school_acceptance.py` | `fast --scope backend -- backend/tests/unit/test_school_acceptance.py` + aceitação local | S17, S18 | M |

## Lanes

| Grupo | Modelo do coordenador | Lanes | Ficheiros quentes |
| :--- | :--- | :--- | :--- |
| 1 | Neon Medium | S1. Depois, em paralelo, A: S2 (`[MOTOR]`) e B: S3 → S4. **Um só PR** com os quatro (commits e revisões por slice) | `models.py`, migração: só S1. `snapshot.py`, `occurrences.py`: só A. `preflight_service.py`: só B |
| 2 | Neon Medium | A: S5 → S7 → S8 (`[MOTOR]`). B: S6 | Motor (`snapshot.py`, `candidate.py`, `candidate_validation.py`): só A. `models.py`, `schemas.py`, migração `0018`: só B |
| 3 | Neon Medium | S9. Depois, em paralelo, A: S10 (`[MOTOR]`) e B: S11. Depois: S12 | `preflight_service.py`, `snapshot.py`: só A. `occurrences.py`, `bulk_import_*`: só B |
| 4 | Neon Medium | S13 → S14. Depois, em paralelo, A: S15 (`[MOTOR]`) e B: S16 | `schemas.py`: S13 antes de S14. Motor e `occurrences.py`: só A. `api/api.py`: só B |
| 5 | Neon Medium | A: S17. B: S18. Depois: S19 | `scripts/test-plan.mjs`: S17 antes de S18 |

Os slices `[MOTOR]` correm com esforço High. Um agente novo por slice; cada PR tem um revisor novo em Neon High.

## Pull requests

| PR | Merge sozinho porque | Prova local antes do PR | Cenário E2E |
| :--- | :--- | :--- | :--- |
| S1–S4 | Juntos porque a conversão sozinha muda o efeito no motor e parte os ecrãs que ainda gravam 1 e -1 (regra de junção do `cronos-planning`; F3 "numa só entrega"). F3-R33 prova o mesmo horário | `integration` completo + auditoria de migrações; `fast --scope backend -- -k scheduler`; `npm run verify:checks`; `e2e --project app -- -g "disponibilidade"` | `availability/marks.spec.js`: marcar Aulas, Dia completo, alternância e almoço, e importar CSV |
| S5 | Escolas sem professores inativos geram igual; as outras deixam de ficar bloqueadas | `fast --scope backend -- -k scheduler`; `test_backend_foundation_contracts.py` | — |
| S6 | Um edifício por escola com `building_id` preenchido; o motor ainda não lê | `integration` completo + auditoria de migrações | — |
| S7, S8 | `building_id` nulo = legado; com um edifício o horário é igual (F3-R33) | `fast --scope backend -- -k scheduler` | — |
| S9 | Sem `building_id`, os endpoints usam o primeiro edifício | `integration -- -k "grid or timeslot"` | — |
| S10 | Liga os edifícios no motor; com um edifício nada muda | `integration -- -k "scheduler or fingerprint"` + medição local | — |
| S11 | Com um edifício cada leitor dá o mesmo | `integration -- -k "occurrence or public_timetable or internship or bulk_import"` | — |
| S12 | Backend dos grupos 2 e 3 em `main`; com um edifício o ecrã é igual | `npm run verify:checks`; `e2e --project app -- -g "edifício"` | `config/buildings.spec.js`: criar edifício e grelha, mover sala e turma, dia noutro edifício, marcar disponibilidade no segundo |
| S13 | Ação nova e opcional | `integration -- -k room_type`; `npm run verify:checks` | — |
| S14 | Tabelas novas vazias; a DSD só acrescenta horas de cargo | `integration` completo + auditoria de migrações | — |
| S15 | Sem cargos não há limite (F3-R33) | `fast --scope backend -- -k scheduler` | — |
| S16 | Endpoints novos; nenhum ecrã os usa ainda | `integration -- -k "roles or meetings"` | — |
| S17 | Backend do grupo 4 em `main` | `npm run verify:checks`; `e2e --project app -- -g "cargos"` | `roles/roles.spec.js`: cargo protegido, reunião sobre aulas com confirmação, diretor de turma |
| S18 | Importação nova, tudo ou nada | `integration -- -k availability_proposal`; `npm run verify:checks` | — |
| S19 | Script local e documentação | `fast --scope backend -- backend/tests/unit/test_school_acceptance.py` + `git diff --check` + links | — |

## Rastreabilidade

| Decisão, invariante ou risco | Slices |
| :--- | :--- |
| F3-D01 a D07 | S6, S9, S10, S12 |
| F3-D08 a D16 | S6, S7, S8, S10, S11, S12 |
| F3-D17 a D24 | S1–S4; S11 e S12 (D19 por edifício) |
| F3-D25, D26 | S3, S10 (D26), S18 |
| F3-D27 a D30 | S1, S2, S4 |
| F3-D31 a D40 | S14, S15, S16, S17 |
| F3-I01 a I08 | S7, S8, S10 (I01–I03); S2 (I04, I05); S15 (I06, I07); S1, S7, S15 (I08 com F3-R33) |
| W01 a W26 | S5 (W01); S13 (W02); S1 (W03–W05, W07, W08, W26); S2 (W06, W08); S3 (W05, W10, W11); S4 (W07–W09); S6 (W12, W13, W19, W26); S7 (W16–W18); S8 (W17, W18); S9 (W14, W25); S10 (W11, W15, W16, W19); S11 (W10, W15, W18); S12 (W20); S14 (W21, W24, W26); S15 (W22); S16, S17 (W23); S18 (W24) |
| F3-R01 a R35 | A coluna "Teste primeiro" de cada slice é a lista de referência. |

## Aceitação com dados reais

Corre no fecho do grupo 5 (`S19`), localmente e nunca em CI, com `backend/scripts/school_acceptance.py --handover-dir <caminho> --phase 3`. Não leva dados reais para o código (`I06`) e cumpre os 6 pontos de [PHASE_3_BUILDINGS_AVAILABILITY_ROLES.md](PHASE_3_BUILDINGS_AVAILABILITY_ROLES.md#verification-procedure):

1. Criar o segundo edifício com a sua grelha. Mover as turmas e salas do polo e registar os dias das turmas que vão à Sede.
2. Importar as propostas e conferir com os [números de controlo](README.md#números-de-controlo): 69 propostas, 796 Aulas, 22 Adicionais e 123 Cargos.
3. Confirmar os avisos de `W11` e, com `W01` A, as horas dos módulos com professor inativo.
4. Gerar pela API com a pré-validação (sem `enqueue_generation` direto) e contar, numa consulta, zero violações de F3-I01 a F3-I06.
5. Conferir à mão as viagens de 2 professores que trabalham nos dois edifícios.
6. Registar horas por colocar, tempo e pico de memória, e comparar com a fase 2 (630 s e 978 s; 516 MiB).

## Related Documents

- [Programa](README.md)
- [Fase 3 — Edifícios, disponibilidade e cargos](PHASE_3_BUILDINGS_AVAILABILITY_ROLES.md)
- [WBS da fase 2](PHASE_2_GENERATION_WBS.md)
- [Command Reference](../00_getting_started/COMMAND_REFERENCE.md#verification-by-change-type)
