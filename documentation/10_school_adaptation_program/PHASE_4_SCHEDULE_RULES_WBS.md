# WBS — Fase 4, Regras do horário

## Purpose

Decompõe [PHASE_4_SCHEDULE_RULES.md](PHASE_4_SCHEDULE_RULES.md) em slices. As decisões `F4-D`, os invariantes `F4-I` e os riscos `F4-R01` a `F4-R28` vivem nesse documento.
Este WBS confirma a passagem da fase 3, acrescenta o que a leitura do código obrigou a decidir (`W01` a `W27`) e regista os riscos `F4-R29` a `F4-R48`.

**Base:** `main` em `4aa8fff8`, última migração `0019_roles_meetings_directors`. Sem pull requests abertos em conflito: apenas Dependabot e três documentos antigos (#129, #130, #142).

**Passagem da fase 3 confirmada no código (`4aa8fff8`):**

- `C05`: `OUTCOME_PARTIAL` (`scheduler/domain/results.py`) e `CandidateSchedule.unplaced` (`domain/candidate.py`). `validate_candidate` exige horas colocadas + horas por colocar = saldo.
- `C06`: `SchoolBuilding` e `building_id` em `Class`, `Room` e `GridVersion` (`models.py`); `PlanningSnapshot.class_building_on`. Uma `Unavailability` com edifício só conta nesse edifício; `Unavailability.physical` conta em todos.
- `C07`: `capacity.rooms_for(snapshot, assignment, period)`. O validador, `eligible_periods`, `available_rooms`, os construtores e `room_assignment.py` passam por ela.
- Riscos abertos que esta fase herda: a semana ISO partida entre duas janelas da pesquisa (`F4-R32`) e o almoço sem edifício (`W07`).

## Intended Reader

O orquestrador de cada grupo, os implementadores e o revisor de cada slice.

## Prerequisites

O sim do responsável às decisões marcadas com **(vê-se)**. Os números de decisão e risco completam-se com o documento da fase, que se lê primeiro.

## Decisões do plano

| ID | Decisão | Razão |
| :--- | :--- | :--- |
| W01 | Tabela única `school_rule`: `kind`, `strength` (`HARD`, `PREFERENCE`), `status` (`ACTIVE`, `OFF`, `TO_CONFIRM`), `starts_on`, `ends_on`, `weekdays`, `dates`, `repeat_weeks` (1 ou 2) com `repeat_anchor`, `start_time`, `end_time`, `params` (JSONB validado por tipo no Pydantic) e quem criou. Os destinatários vivem em `school_rule_target` (`role` `INCLUDE` ou `EXCEPT`), com uma FK composta por espécie: professor, turma, disciplina, módulo, curso, sala ou edifício, e um `CHECK` que exige exatamente uma. Apagar um destinatário apaga a sua linha (`ON DELETE CASCADE`). `school_rule.target_count` guarda quantos eram: se faltar algum, a regra conta como **por confirmar** e não se aplica. | F4-D18, D19, D29, `I05`, F4-R27. Sem a contagem, apagar uma turma alargava a regra a todas (F4-R47). |
| W02 | 17 tipos: `UNAVAILABLE`, `SWAP_DAY`, `NO_LESSONS`, `SUBJECT_WINDOW`, `ROLE_MARGIN`, `TEACHER_HOURS`, `TEACHER_DAYS`, `MAX_SIMULTANEOUS`, `BLOCK_EXCEPTION`, `BALANCE_CLASSES`, `PRIORITY_CLASSES`, `ROOM_REQUIRED`, `ROOM_PREFERRED`, `ROOM_RESERVED`, `ROOM_FORBIDDEN`, `ROOM_EXCEPTION` e `FIXED_LESSON`. Um tipo só se pode criar quando o motor o cumpre: a API aceita só as chaves do registo `TRANSLATORS` de `I/rule_translation.py`. | Cada slice entra sozinho em produção sem prometer o que ainda não faz. |
| W03 | `scheduler/domain/school_rules.py` é puro: `in_force_on(rule, day)`, `state_on(rule, today)` (por começar, em vigor, terminou), `rule_conflicts(rules)` e a validação de cada tipo. `TO_CONFIRM` e `OFF` nunca chegam ao motor. | F4-D20, D21, D22, F4-I02. Um só sítio para a vigência. |
| W04 | O motor recebe um só campo novo, `PlanningSnapshot.school_rules: SchoolRuleSet \| None = None` (`domain/rule_primitives.py`). `infrastructure/rule_translation.py` traduz os tipos para primitivas. `SchoolRuleSet` traz o seu `to_dict` e `from_dict`: `serialization.py` e `placement_model._lunch_cache_salt` usam-nos uma só vez, no `S2`, e as primitivas seguintes entram sem lhes tocar. Omite-se quando é nulo. | `C08`, F4-I05, F4-I06 e F4-R26 num só sítio. O motor não conhece os tipos da escola. |
| W05 | Primitivas por aula: `AssignmentBlock(assignment_id, intervalo, rule_id)`, verificada em `capacity._is_unavailable` e em `lesson_violations`. Serve `UNAVAILABLE` limitada a turmas, `NO_LESSONS` de uma disciplina e `SUBJECT_WINDOW` (o complemento das horas permitidas). `UNAVAILABLE` geral usa `Unavailability.physical` com as horas da regra; limitada a um edifício, usa o `building_id`. | Os construtores já passam por `eligible_periods`: não mudam. `C09`. |
| W06 | `SWAP_DAY`: na data de destino valem as marcas do dia da semana da data de origem, no edifício indicado; na data de origem o professor não está disponível. | Reutiliza `mark_at`. |
| W07 **(vê-se)** | Turnos de almoço em `building_lunch_turn (building_id, start_time, end_time)`, até dois por edifício. Aplicam-se às turmas. Os professores mantêm a janela única da escola. Num edifício sem turnos nada muda. | F4-D07, D09. A regra `LunchRule` de hoje fica intacta. |
| W08 | **Turno de um dia:** manhã e tarde são as aulas antes e depois do almoço da turma nesse dia. Se nenhuma aula fica antes ou nenhuma fica depois de um turno de almoço livre, é um dia de um só turno. Aulas nos dois turnos de almoço são recusadas. A duração do almoço conta-se em tempos da grelha saltados, sem os intervalos: 1 é o preferido, 2 aceita-se, 3 recusa-se. Sem turnos definidos, usa-se a janela única. | F4-D03, D08. Exemplo de F4-R06: das 12:25 às 15:45 saltam-se 3 tempos. |
| W09 **(vê-se)** | Em `organization_grid_settings`: `class_max_day_minutes`, `class_max_week_minutes` (nulos = sem limite), `short_day_enabled`, `short_day_single_minutes` (180), `short_day_each_minutes` (120), `short_day_with_group_minutes` (180). Só o limite 7 e 35 nasce ligado, e só nas escolas novas. A semana é a semana ISO. | F4-D01 a D05, `I02`. |
| W10 | Um dia curto é aceite pelo validador só quando se prova nesse candidato: (a) da data em diante, a turma tem menos minutos do que o mínimo; (b) da data em diante, nenhum dia da turma tem tempos possíveis (grelha, calendário, marcas da turma e regras que proíbem) que cheguem ao mínimo; (c) o dia tem aulas protegidas ou em hora marcada. Fora disso, os construtores desfazem o dia, como `release_broken_days`, e o que não couber fica por colocar com a causa. | F4-D06 com uma regra que se verifica sem adivinhar. |
| W11 | **Regra que proíbe e regra que pede.** Máximos, proibições e salas são invariantes do validador. Mínimos, horas exatas, aulas em hora marcada e grupos são pedidos: o motor coloca-os primeiro, e `rule_shortfalls(snapshot, candidate)` lista o que faltou. Nunca invalidam a proposta. "Exatas" = máximo que proíbe + mínimo que pede. | F4-I01, `C05`, `I04`. Uma regra impossível nunca deixa a escola sem horário. |
| W12 **(vê-se)** | A proposta mostra **Regras não cumpridas** (frase, o que faltou) e **Exceções** (dias curtos e blocos curtos, com turma e data). Calculam-se em `D/rule_shortfalls.py` e seguem o caminho das métricas: `application/publishing.py`, `I/proposals.py`, `I/queries.py`, `schemas.py`. O `S5` liga esse caminho com listas vazias; `S6` e `S9` enchem-nas. `scheduler_version_unplaced_v1` ganha `cause_detail` (texto nulo) com a frase da regra ou o nome da sala. Causas novas: `CLASS_HOUR_LIMIT`, `SHORT_DAY`, `CLASS_LUNCH`, `BLOCK_SHAPE`, `SCHOOL_RULE`, `ROOM_RULE`, `ROOM_TOO_SMALL`. | F4-I01 pede o nome da regra como causa. |
| W13 | `TEACHER_HOURS`: professor, turmas e dias da semana opcionais, mínimo e máximo por semana ISO, `proportional`. Proporcional = valor × dias de aulas da semana ÷ 5, arredondado ao tempo mais próximo; o ecrã mostra-o por semana antes de gerar. `TEACHER_DAYS`: máximo de dias com aulas por semana. "Num só dia" = as duas regras juntas. | F4-D26, F4-R13. |
| W14 | `ROLE_MARGIN` (F4-D43): a margem de um professor nas datas da regra. A parte que não cede usa a média exata (`Fraction`) das margens dos 5 dias da semana e arredonda no fim, para cima ao minuto. `non_yielding_minutes` passa a aceitar essa fração. | F4-I02 numa semana que a regra só cobre em parte (F4-R34). |
| W15 | `NO_LESSONS` com módulo: `ModuleHold`. Uma aula com créditos desse módulo é proibida no intervalo; os construtores limitam os minutos acumulados até ao fim do intervalo ao que falta antes do módulo. Com o módulo já começado, a atribuição não tem aulas no intervalo. | F4-R14, F4-R33. Partir a unidade de ensino mudaria a identidade das aulas publicadas. |
| W16 **(vê-se)** | Em `subject`: `is_technological`, `block_min`, `block_max`, `block_day_max`, `block_single_shift`, `is_concentrated` e `requires_computers`. Marcar "tecnológica" propõe 2, 4, 4 e um só turno. A página Disciplinas permite marcar várias de uma vez. | F4-D10 a D12, D14, D28. São 122 de 150 disciplinas: uma a uma não serve. |
| W17 | O bloco conta-se por atribuição (turma, disciplina e professor). Os tempos são seguidos quando não há outro tempo da grelha entre eles. Os máximos e o turno único são invariantes. O mínimo cumpre-se numa primeira passagem; só as horas que ficariam por colocar entram em blocos curtos, listados em Exceções. `BLOCK_EXCEPTION` muda mínimo e máximo de um professor ou turma nas suas datas. | F4-D13. "Não há outra forma" não se prova numa aula isolada. |
| W18 | Concentrada: relação nova `concentration_order` entre as atribuições do mesmo professor na mesma disciplina, por ordem: já começadas, menos horas em falta, id. A seguinte começa depois da última aula colocada da anterior, mesmo que a anterior fique incompleta. | F4-D14. `precedences` impediria todas as turmas seguintes quando a primeira não acaba (F4-R37). |
| W19 **(vê-se)** | Critério novo `subject_together` em "Prioridades do horário": "Aulas da mesma disciplina seguidas e no mesmo turno". Uma escola sem a chave gravada usa **Ignorar** (`I02`); as novas nascem com Importante. O equilíbrio dos turnos de almoço é um custo pequeno por turma e dia, sem ecrã. Os dois medem-se com `pilot-real`; o que não ajudar sai do motor e fica no [registo](../03_scheduler_engine/SCHEDULE_PRIORITIES_ENGINEERING_LOG.md). | F4-D08, D15. A regra "uma disciplina por dia" fica de fora (F4-D44). |
| W20 | `BALANCE_CLASSES` e `PRIORITY_CLASSES` só mudam a ordem com que `constructive.py` e `annual_model.py` escolhem as turmas de um professor. Nunca deixam horas por colocar. | São preferências na escola piloto. |
| W21 | Salas dentro de `rooms_for`: `ROOM_FORBIDDEN` e `ROOM_RESERVED` retiram; `ROOM_REQUIRED` restringe, por esta ordem: regra com turma, com professor, com disciplina, com curso. Uma regra pode valer só para as disciplinas tecnológicas da turma. O tipo e a lotação continuam a valer. `ROOM_PREFERRED`, com salas por ordem, e os cursos da sala entram em `room_choice_costs`, depois da sala da turma. `ROOM_EXCEPTION` torna preferida a sala obrigatória e dispensa os computadores nas suas datas. Um conjunto vazio dá horas por colocar, nunca `NO_ELIGIBLE_ROOM`. | F4-D29 a D33, F4-R15 a R18. |
| W22 | `room.computers` (0 por omissão) e `room_course`. Uma disciplina que exige computadores aceita salas com pelo menos 1. Entram no CSV de salas e de disciplinas como colunas opcionais. | F4-D27, D28. Os dados não dizem quantos computadores são precisos. |
| W23 **(vê-se)** | `FIXED_LESSON` serve "Aula em hora marcada" e "Atividade fora da escola" (com local). `infrastructure/pin_resolution.py` transforma cada uma em `Pin(assignment_id, period, room_ids, rule_id)` ao carregar o snapshot, dentro das horas indicadas e do saldo. O local é um edifício com pelo menos uma sala, e essa sala serve seja qual for o seu tipo. Num local sem grelha própria, duas turmas podem usar a mesma sala à mesma hora. Antes e depois da atividade, a turma tem o tempo de viagem livre. A turma, a disciplina e o professor têm de ter uma atribuição; senão recusa-se ao guardar. | F4-D39, D40, F4-R22, R38, R39. Dois conceitos, uma primitiva. |
| W24 **(vê-se)** | Grupo: `student_group` (nome, professor, sala, minutos por semana, tempos por dia 1 ou 2, disciplina, datas) e `student_group_class` (número de alunos, `linked`). Ao guardar, recusa-se com `409 group_impossible` quando duas turmas ligadas têm o mesmo professor na disciplina e não têm aula conjunta. A mensagem diz o professor e as turmas, e o ecrã mostra duas saídas: **Tirar da ligação** ou **Criar outro grupo**. | F4-D35 a D38 (resposta A02). |
| W25 | `domain/group_slots.py` escolhe as horas de cada grupo antes da pesquisa: todos livres, o mesmo dia e hora no maior número de semanas, de preferência no início ou no fim do dia. As disciplinas ligadas tornam-se `Pin`; as turmas do grupo ficam ocupadas para tudo o resto. A aula do grupo guarda-se em `scheduler_group_lesson_v1` e no candidato (`group_lessons`), nunca em `scheduler_lesson_v1`: não tem módulo, não dá créditos, não tem sumário. O horário da turma, do professor e as salas livres mostram-na. | F4-D36, D37. `scheduler_lesson_v1.assignment_id` é obrigatório. |
| W26 | Cada slice que muda a validação sobe `VALIDATOR_VERSION` (hoje `v14`). Tabelas novas: RLS forçado, FKs compostas, `PRIVACY_TABLES` e `test_tenant_isolation_complete.py`. Criar, mudar ou desligar uma regra, um grupo ou um limite chama `record_scheduler_change` e entra em `generation_input_snapshot`. Os dois testes que fixam `"v14"` passam a comparar com a constante, no `S2`. Limites do motor, tempos e memória não mudam. | `I05`, `I09`, F4-I05. |
| W27 **(vê-se)** | Criar uma regra não muda nenhuma aula: mostra quantas publicadas ficam contra ela. Só quando a direção manda atualizar o horário é que as regras que proíbem horas (`UNAVAILABLE`, `NO_LESSONS`, `SUBJECT_WINDOW`) libertam as aulas futuras, também dentro da janela de estabilidade, como já faz uma interrupção do calendário. `is_released_from_window` passa a receber os `AssignmentBlock`. As outras regras não mexem nas aulas dentro da janela. As aulas passadas nunca mudam. Exceção (decisão do responsável de 22 de dezembro de 2026): numa troca de dia, cada aula publicada futura que a troca tira do dia antigo passa para uma hora livre do dia novo, também dentro da janela. Mantém a identidade, o professor e o crédito. Nada mais de novo entra na janela. Sem hora livre, a aula sai como antes. | F4-D25, F4-I03, F4-R24 e R48. Sem isto, umas férias que começam para a semana não teriam efeito. |

## Regra dos testes com edifícios

Um teste desta fase com edifícios usa sempre **horas diferentes em cada edifício** (09:00, 10:10… e 08:30, 09:40…) e **pelo menos um professor que dá aulas nos dois e só tem marcas num deles**.
Os modelos são `_marked_only_school` em `unit/test_scheduler_buildings_construction_v1.py` e `build_buildings_pilot_shape`. O `S7` acrescenta a esta última um professor partilhado com marcas num só edifício, que hoje não existe.
Aplica-se a F4-R02, R05, R06, R10, R22, R23, R28 a R31, R35, R39, R44 e R48. O revisor recusa um teste destes com horas iguais.

## Contratos novos

| Nome | Sentido |
| :--- | :--- |
| `C08`: `school_rule`, `school_rule_target`, `SchoolRuleSet` | Regra com tipo, força, estado, vigência e destinatários; o motor só vê primitivas. |
| `C09`: `lesson_violations`, `day_violations`, `week_violations` | Três funções puras e públicas em `candidate_validation.py` e `domain/class_day_shape.py`: só a aula; o dia da turma; a semana da turma ou do professor. A fase 5 chama as três. |
| `rule_shortfalls`, `Pin`, `GroupLesson` | O que as regras que pedem não conseguiram; aula em posição fixa; aula de grupo sem crédito. |
| API | `/api/v1/school-rules` (CRUD), `POST /api/v1/school-rules/preview` (aulas publicadas afetadas e conflitos), `/api/v1/student-groups` (CRUD), `/api/v1/school/settings/class-hours` (limites, dia curto, turnos de almoço). |

## Inventário acrescentado

Confirmado em `4aa8fff8`. Ficheiros que faltam no inventário da fase:

| Ficheiro | Porque muda | Slice |
| :--- | :--- | :--- |
| `scheduler/application/publishing.py`, `I/proposals.py`, `I/queries.py`, `I/operations.py`, `services/public_timetable_service.py` | Causas com detalhe, exceções e regras não cumpridas; aulas de grupo | S5, S22 |
| `D/capacity.py`; `D/role_capacity.py` | `_is_unavailable`, `is_released_from_window`, `rooms_for`; margem de `W14` | S2, S14, S20; S9 |
| `I/occurrences.py` (`_substitute_exclusions`; lê `teacher_unavailable`) | Os substitutos respeitam as regras por aula, dia e semana | S2, S9, S14, S22 |
| `services/progression_service.py`, `D/progression.py` (`ABOVE_35_HOURS`) | Disponibilidade com regras; o limite passa a ser o da escola | S3, S8 |
| `I/recovery_construction.py`, `I/search.py` | Leem os pesos das prioridades | S16 |
| `services/school_readiness_service.py`, `foundation_service.py` | Copia em SQL a escolha de salas; valores das escolas novas | S14; S8, S16 |
| `unit/test_scheduler_availability_marks_v1.py`, `test_scheduler_inactive_teacher_v1.py` | Fixam `"v14"` | S2 |
| `Constraint`: 13 ficheiros de teste e `e2e/scheduler/generation.spec.js` | Passam para `school_rule` | S24 |
| Frontend: `App.jsx`, `roleAccess.js`, `appNavigation.js`, `GenerationStatusPanel.jsx`, `DraftPanel.jsx`, `tutorialContent.js`, `tutorialApiAdapter.js`, `e2e/smoke/real-stack.spec.js` | Página nova, causas, exceções e tutorial | S4, S8, S12, S15, S23 |

## Riscos novos

| ID | Perigo | Cenário (teste que falha primeiro) | Resultado exato esperado |
| :--- | :--- | :--- | :--- |
| F4-R29 | Horas de edifícios | "Não disponível das 09:00 às 10:00" sem edifício; edifício 1 com tempos às 09:00 e 10:10, edifício 2 às 08:30 e 09:40 | Proibidos: 09:00 no edifício 1; 08:30 e 09:40 no edifício 2. Com a regra só no edifício 1, só o seu 09:00 |
| F4-R30 | Limites e edifícios | Turma com a quarta-feira noutro edifício; limites 7 e 35 | No máximo 420 minutos por dia e 2 100 por semana, somando os dois edifícios |
| F4-R31 | Almoço por edifício | Edifício 1 com turnos 12:30 e 13:30; edifício 2 sem turnos | No edifício 2 vale a janela única, com o mesmo resultado de hoje |
| F4-R32 | Semana partida | Início numa quarta-feira; limite de 35 | No máximo 2 100 minutos em cada semana ISO, também na que fica entre duas janelas |
| F4-R33 | Módulo começado | "Zero horas do módulo M" com M a meio | Nenhuma aula dessa atribuição no intervalo; continua no dia seguinte ao fim |
| F4-R34 | Margem com datas | Cargo de 80 h por ano, margem da escola 50%; regra de 100% | Semana toda na regra: 0 minutos não cedem. Só segunda e terça: 36 minutos. Sem regra: 60 |
| F4-R35 | Pedido impossível | "Exatamente 12 horas", só 10 possíveis | 10 colocadas, proposta válida, "faltam 2 horas" em Regras não cumpridas |
| F4-R36 | Contradição | "Não disponível" de 10 dias e "exatamente 12 horas" no mesmo período | As duas frases aparecem antes de gerar; Gerar continua ligado |
| F4-R37 | Concentrada incompleta | A primeira turma não acaba por falta de tempo comum | A segunda recebe as suas horas depois da última aula da primeira; nenhuma hora a mais por colocar |
| F4-R38 | Local partilhado | Duas turmas na mesma sala de um local exterior à mesma hora | Aceite. Numa sala da escola: `RESOURCE_CONFLICT` |
| F4-R39 | Viagem da turma | Atividade fora até às 12:25, viagem de 30 minutos | O tempo das 12:30 é recusado; o das 13:30 é aceite |
| F4-R40 | Disciplina acabada | A disciplina ligada de uma turma acaba a meio do ano | O grupo continua; a turma fica sem aulas a essa hora |
| F4-R41 | Regras antigas | `teacher_unavailable`, `specific_room`, `lock_time` e `teacher_preferred` gravadas | As três primeiras passam a `UNAVAILABLE`, `ROOM_REQUIRED` e `FIXED_LESSON`; a última já é uma marca. O digest do candidato não muda para as duas primeiras |
| F4-R42 | Nada muda | Fixtures de `lab/` sem regras, limites nem grupos | O mesmo digest do candidato de hoje, em cada slice `[MOTOR]` |
| F4-R43 | Dia com grupo | Grupo de 2 horas e 2 outras horas nesse dia | Recusado; com 3 outras horas, aceite |
| F4-R44 | Contagem entre edifícios | Limite de 2; aulas da disciplina 09:00–10:00 no edifício 1, 08:30–09:30 e 09:40–10:40 no edifício 2 | Aceite: nunca há 3 ao mesmo tempo. Uma quarta aula 09:00–10:00 é recusada |
| F4-R45 | Quinzena | Regra de 15 em 15 dias com data própria; gerar outra vez três semanas depois | As mesmas semanas; a data não muda |
| F4-R46 | Grupo publicado | Grupo com aulas publicadas e protegidas; mudar a hora | As protegidas ficam e ocupam professor e sala; as outras mudam |
| F4-R47 | Destinatário apagado | "Não disponível" do professor A só na turma B; apagar a turma B | A regra passa a por confirmar, aparece no aviso e A continua com aulas nas outras turmas |
| F4-R48 | Férias já para a semana | Férias que começam dentro da janela de estabilidade, com aulas publicadas | Ao guardar: nenhuma aula muda e o ecrã diz quantas. Ao atualizar: zero aulas de A nesses dias; as passadas ficam |

## Slices

Caminhos relativos a `backend/app/`, `backend/tests/` e `frontend/src/`. Testes novos de base de dados em `integration/committed/`. `D/` = `scheduler/domain/`, `I/` = `scheduler/infrastructure/`. Cada slice atualiza o guia da sua área quando muda um contrato.

| ID | Grupo | Comportamento | Write set | Teste primeiro | Prova | Depende | Tam. |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| S1 | 1 | Migração `0020`: tabela de regras; domínio puro da vigência e dos conflitos (`W01` a `W03`) | `models.py`, `schemas.py`, `0020_school_rules.py`, `D/school_rules.py`, `scripts/privacy.py`, `test_tenant_isolation_complete.py` | R11, R12, R27, R36, R45, R47 em `unit/test_school_rules.py` e `test_school_rules_schema.py` | `integration -- -k school_rules` + auditoria de migrações | — | M |
| S2 | 1 | `[MOTOR]` `UNAVAILABLE`, `SWAP_DAY` e `NO_LESSONS` sem módulo no snapshot, no validador, na janela de estabilidade e nas substituições (`W04` a `W06`, `W27`) | `D/rule_primitives.py`, `D/candidate.py`, `D/candidate_validation.py`, `D/capacity.py`, `D/serialization.py`, `D/diagnostics.py`, `I/rule_translation.py`, `I/snapshot.py`, `I/placement_model.py` (só a chave da cache), `I/occurrences.py`, `services/scheduler_fingerprint_service.py`, os dois testes de `"v14"` | R10 a R12, R24, R26, R29, R42, R48 em `unit/test_scheduler_school_rules_v1.py` e `test_school_rules_snapshot.py` | `fast --scope backend -- -k "scheduler and school_rules"` | S1 | M |
| S3 | 1 | API das regras: criar, mudar, desligar, aulas afetadas, conflitos e avisos `RULE_CONFLICT` e `RULE_TO_CONFIRM` (`W02`) | `services/school_rule_service.py`, `endpoints/school_rules.py`, `api/api.py`, `preflight_service.py`, `progression_service.py`, `scripts/test-plan.mjs` | R24, R27, R36, R47 em `test_school_rules_api.py` | `integration -- -k "school_rules or preflight or progression"` | S2 | M |
| S4 | 1 | Ecrã **Regras**: lista em frases, filtros, criar, copiar, desligar, histórico (F4-D17, D20, D21, D23 a D25) | `pages/SchoolRules.jsx`, `features/schoolRules/`, `App.jsx`, `roleAccess.js`, `components/appNavigation.js`, `features/tutorial/`, `e2e/config/rules.spec.js`, `e2e/smoke/real-stack.spec.js`, `scripts/test-plan.mjs` | `SchoolRules.test.jsx`, `RuleForm.test.jsx` | `npm run verify:checks`; `e2e --project app -- -g "regras"` | S3 | M |
| S5 | 2 | Migração `0021`: limites, dia curto, turnos de almoço e `cause_detail`; API; caminho das exceções e das regras não cumpridas (`W07`, `W09`, `W12`) | `models.py`, `I/models.py`, `schemas.py`, `0021_class_hour_rules.py`, `services/settings_service.py`, `endpoints/org_settings.py`, `application/publishing.py`, `I/proposals.py`, `I/queries.py`, `D/rule_shortfalls.py`, `scripts/privacy.py`, `test_tenant_isolation_complete.py` | Turnos sobrepostos dão `422`; escola existente fica com nulos; `cause_detail` chega à API, em `test_class_hour_settings.py` | `integration -- -k "class_hour or unplaced"` + auditoria de migrações | Grupo 1 | M |
| S6 | 2 | `[MOTOR]` Domínio e validador: horas da turma, forma do dia, almoço e exceções (`W08`, `W10`) | `D/class_day_shape.py`, `D/rule_primitives.py`, `D/rule_shortfalls.py`, `D/candidate_validation.py`, `D/diagnostics.py`, `I/rule_translation.py`, `I/snapshot.py`, `scheduler_fingerprint_service.py` | R01, R02, R04 a R06, R30, R31, R43 em `unit/test_scheduler_class_hours_validation_v1.py` | `fast --scope backend -- -k class_hours` | S5 | M |
| S7 | 2 | `[MOTOR]` Os construtores e os modelos cumprem horas, dia curto e almoço; prova de escala | `I/constructive.py`, `construction_support.py`, `recovery_construction.py`, `placement_model.py`, `annual_model.py`, `class_day_compaction.py`, `scheduler/lab/pilot_shape.py` | R01 a R05, R28, R30, R32, R42 em `unit/test_scheduler_class_hours_construction_v1.py` | `fast --scope backend -- -k scheduler` + medição local | S6 | M |
| S8 | 2 | Secção **Horas das turmas** em `/config`; causas e exceções na proposta; limite da escola na Progressão; 7 e 35 nas escolas novas (`W09`, `W12`) | `features/schoolConfig/ClassHoursSection.jsx`, `features/schoolConfig/data.js`, `pages/SchoolConfig.jsx`, `DraftPanel.jsx`, `GenerationStatusPanel.jsx`, `D/progression.py`, `progression_service.py`, `foundation_service.py`, `tutorialApiAdapter.js`, `e2e/config/class-hours.spec.js` | `ClassHoursSection.test.jsx`, `DraftPanel.test.jsx`; escola nova em `test_class_hour_settings.py` | `npm run verify:checks`; `e2e --project app -- -g "horas das turmas"` | S7 | M |
| S9 | 3 | `[MOTOR]` `TEACHER_HOURS`, `TEACHER_DAYS` e `ROLE_MARGIN`; regras não cumpridas (`W11`, `W13`, `W14`) | `D/rule_primitives.py`, `D/rule_shortfalls.py`, `D/role_capacity.py`, `D/candidate.py`, `D/candidate_validation.py`, `I/rule_translation.py`, `constructive.py`, `recovery_construction.py`, `placement_model.py`, `annual_model.py`, `occurrences.py` | R13, R34, R35, R42 em `unit/test_scheduler_teacher_limits_v1.py` | `fast --scope backend -- -k "scheduler and teacher_limits"` | Grupo 2 | M |
| S10 | 3 | Migração `0022`: blocos e marcas da disciplina, computadores e cursos da sala; API e CSV (`W16`, `W22`) | `models.py`, `schemas.py`, `0022_subject_blocks_room_equipment.py`, `services/subject_service.py`, `room_service.py`, `endpoints/subjects.py`, `rooms.py`, `bulk_import_policy.py`, `bulk_import_service.py`, `scripts/privacy.py`, `test_tenant_isolation_complete.py` | CSV sem as colunas novas não muda nada; marcar 3 disciplinas de uma vez, em `test_subject_blocks.py` | `integration -- -k "subject_blocks or bulk_import"` + auditoria de migrações | Grupo 2 | M |
| S11 | 3 | `[MOTOR]` Blocos, `BLOCK_EXCEPTION` e disciplinas concentradas (`W17`, `W18`) | `D/block_shape.py`, `D/rule_primitives.py`, `D/rule_shortfalls.py`, `D/candidate_validation.py`, `I/rule_translation.py`, `I/snapshot.py`, `constructive.py`, `recovery_construction.py`, `placement_model.py`, `class_day_compaction.py`, `scheduler_fingerprint_service.py` | R08, R09, R25, R37, R42 em `unit/test_scheduler_blocks_v1.py` | `fast --scope backend -- -k "scheduler and blocks"` | S9, S10 | M |
| S12 | 3 | Ecrãs: blocos na disciplina e em várias de uma vez; regras de horas, dias, margem dos cargos e exceção de bloco; Regras não cumpridas | `pages/Subjects.jsx`, `components/Forms/SubjectForm.jsx`, `features/schoolRules/`, `DraftPanel.jsx`, `tutorialApiAdapter.js`, `e2e/config/rules.spec.js` | `SubjectForm.test.jsx`, `RuleForm.test.jsx` | `npm run verify:checks`; `e2e --project app -- -g "blocos"` | S11 | M |
| S13 | 4 | `[MOTOR]` `NO_LESSONS` com módulo, `SUBJECT_WINDOW` e `MAX_SIMULTANEOUS` (`W05`, `W15`) | `D/rule_primitives.py`, `D/candidate_validation.py`, `I/rule_translation.py`, `constructive.py`, `recovery_construction.py`, `placement_model.py`, `annual_model.py`, `occurrences.py` | R14, R23, R33, R42, R44 em `unit/test_scheduler_subject_rules_v1.py` | `fast --scope backend -- -k subject_rules` | Grupo 3 | M |
| S14 | 4 | `[MOTOR]` Regras de sala, computadores e cursos (`W21`, `W22`) | `D/capacity.py`, `D/home_rooms.py`, `D/rule_primitives.py`, `D/candidate_validation.py`, `D/diagnostics.py`, `I/rule_translation.py`, `I/snapshot.py`, `I/room_assignment.py`, `occurrences.py`, `preflight_service.py`, `school_readiness_service.py`, `scheduler_fingerprint_service.py` | R15 a R18, R42 em `unit/test_scheduler_room_rules_v1.py` | `fast --scope backend -- -k room_rules` + `integration -- -k "preflight or readiness"` | S13 | M |
| S15 | 4 | Ecrãs das salas, das regras de sala e das regras de disciplina | `pages/Rooms.jsx`, `components/Forms/RoomForm.jsx`, `features/schoolRules/`, `GenerationStatusPanel.jsx`, `tutorialApiAdapter.js`, `e2e/config/room-rules.spec.js` | `RoomForm.test.jsx`, `RuleForm.test.jsx` | `npm run verify:checks`; `e2e --project app -- -g "regras de sala"` | S14 | M |
| S16 | 4 | `[MOTOR]` Critério `subject_together` e equilíbrio dos turnos de almoço, com medição (`W19`) | `D/priorities.py`, `priority_value.py`, `priority_metrics.py`, `constructive.py`, `construction_support.py`, `recovery_construction.py`, `placement_model.py`, `search.py`, `foundation_service.py`, `schedulePriorities.js`, `SchedulePrioritiesSection.jsx`, `DraftPanel.jsx`, registo de engenharia | R07, R42 e chave em falta em `unit/test_scheduler_subject_together_v1.py` | `fast --scope backend -- -k "scheduler and (priorities or subject_together)"` + medição local | S14 | M |
| S17 | 5 | `[MOTOR]` `BALANCE_CLASSES` e `PRIORITY_CLASSES`, com medição (`W20`) | `D/rule_primitives.py`, `I/rule_translation.py`, `constructive.py`, `annual_model.py`, `features/schoolRules/` | Diferença máxima de 1 hora por semana entre 2 turmas com horas para isso; R42, em `unit/test_scheduler_class_order_v1.py` | `fast --scope backend -- -k class_order` + medição local | Grupo 4 | S |
| S18 | 5 | Migração `0023`: grupos e aulas de grupo; API com recusa do grupo impossível (`W24`) | `models.py`, `I/models.py`, `schemas.py`, `0023_student_groups.py`, `services/student_group_service.py`, `endpoints/student_groups.py`, `api/api.py`, `scripts/privacy.py`, `test_tenant_isolation_complete.py`, `scripts/test-plan.mjs` | R20, R21, R27 em `test_student_groups.py` | `integration -- -k student_groups` + auditoria de migrações | Grupo 4 | M |
| S19 | 5 | `[MOTOR]` Aula em hora marcada (`W23`, sem local) | `D/rule_primitives.py`, `D/rule_shortfalls.py`, `I/pin_resolution.py`, `I/rule_translation.py`, `I/snapshot.py`, `constructive.py`, `recovery_construction.py`, `placement_model.py`, `annual_model.py`, `class_day_compaction.py`, `school_rule_service.py` | R35 com hora marcada e R42 em `unit/test_scheduler_pins_v1.py` | `fast --scope backend -- -k "scheduler and pins"` | S17 | M |
| S20 | 5 | `[MOTOR]` Atividade fora da escola: local, viagem e sala partilhada (`W23`) | `D/rule_primitives.py`, `D/capacity.py`, `D/travel.py`, `D/candidate_validation.py`, `I/pin_resolution.py`, `constructive.py`, `recovery_construction.py`, `placement_model.py`, `room_assignment.py`, `school_rule_service.py` | R22, R38, R39, R42 em `unit/test_scheduler_outside_activity_v1.py` | `fast --scope backend -- -k outside_activity` | S19 | M |
| S21 | 6 | `[MOTOR]` Grupos: escolha das horas e turmas ligadas (`W25`) | `D/group_slots.py`, `D/rule_primitives.py`, `D/candidate.py`, `D/candidate_validation.py`, `D/serialization.py`, `I/pin_resolution.py`, `I/snapshot.py`, `scheduler_fingerprint_service.py` | R19, R21, R40, R43 em `unit/test_scheduler_groups_v1.py` | `fast --scope backend -- -k "scheduler and groups"` | Grupo 5 | M |
| S22 | 6 | Guardar as aulas de grupo e mostrá-las nos horários; o professor do grupo conta como ocupado nas substituições (`W25`) | `application/publishing.py`, `I/proposals.py`, `I/snapshot.py`, `I/operations.py`, `occurrences.py`, `public_timetable_service.py`, `schemas.py` | R46 em `test_group_lessons.py` | `integration -- -k "group_lessons or proposal or public_timetable"` | S21 | M |
| S23 | 6 | Ecrãs: Grupos (separador de Regras), hora marcada e atividade fora; aula de grupo no horário | `features/schoolRules/`, `pages/SchoolRules.jsx`, componentes de horário, `tutorialApiAdapter.js`, `e2e/config/groups.spec.js` | `StudentGroupForm.test.jsx` | `npm run verify:checks`; `e2e --project app -- -g "grupo"` | S22 | M |
| S24 | 7 | Retirar `Constraint`: a migração `0024` converte e esvazia; saem a API e os leitores. Uma regra guarda horas, não tempos: sai a pergunta "copiar ou descartar" ao mudar a grelha | `0024_convert_constraints.py`, `D/constraint_policy.py`, `I/snapshot.py`, `occurrences.py`, `schedule_service.py`, `grid_change_service.py`, `timeslot_service.py`, `preflight_service.py`, `progression_service.py`, `resource_removal.py`, `scheduler_fingerprint_service.py`, `endpoints/schedule.py`, `schemas.py`, `SchoolConfigSections.jsx`, testes do inventário | R41 em `test_constraint_conversion.py` | `integration` completo + auditoria de migrações | Grupo 6 | M |
| S25 | 7 | Apagar a tabela vazia (`0025`), depois de o `S24` estar em produção | `models.py`, `0025_drop_constraint.py`, `scripts/privacy.py` | A migração recusa se a tabela tiver linhas | `integration -- -k "constraint or tenant"` + auditoria de migrações | S24 | S |
| S26 | 7 | Aceitação local (`--phase 4`), guias, Glossário, `D19` do tech spec do motor e nota de passagem | `scripts/school_acceptance.py`, `school_acceptance_phase4.py`, guias de `02`, `03`, `05`, `06`, `GLOSSARY.md`, `PHASE_4_SCHEDULE_RULES.md` | `unit/test_school_acceptance_phase4.py` | `fast --scope backend -- tests/unit/test_school_acceptance_phase4.py` + aceitação local | S24 | M |

## Lanes

| Grupo | Lanes | Ficheiros quentes |
| :--- | :--- | :--- |
| 1 | S1 → S2 → S3 → S4. Cada slice parte do ramo do anterior logo que este tem commit | `test-plan.mjs`: S3 antes de S4 |
| 2 | S5 → S6 → S7 → S8. A secção de `/config` do S8 pode começar depois do S5 | `rule_shortfalls.py`: S5 antes de S6 |
| 3 | A: S9 (`[MOTOR]`) e B: S10. Depois A: S11 e B: a parte de Disciplinas do S12. No fim, o resto do S12 | Motor: só A. `models.py`, `schemas.py`, migração: só S10 |
| 4 | S13 → S14. Depois A: S15 e B: S16 (`[MOTOR]`) | `DraftPanel.jsx`: só S16. `features/schoolRules/`: só S15 |
| 5 | A: S17 → S19 → S20 (`[MOTOR]`) e B: S18 | Motor: só A. `models.py`, `schemas.py`, `api/api.py`: só B |
| 6 | S21 → S22 → S23. Os formulários do S23 podem começar com o S21 | `I/snapshot.py`: S21 antes de S22 |
| 7 | S24 → S25. O verificador do S26 começa ao lado do S24 | `snapshot.py`: só S24 |

Os slices `[MOTOR]` têm dois revisores (ver [Review](../../.agents/skills/cronos-plan-execution/SKILL.md#6-review)). O modelo dos agentes vem na mensagem de arranque do grupo. Se `node scripts/ci-minutes.mjs` previr mais de 2 700 minutos no mês, juntar S1 com S2, S3 com S4, S5 com S6 e S19 com S20.

## Pull requests

| PR | Merge sozinho porque | Prova local antes do PR | Cenário E2E |
| :--- | :--- | :--- | :--- |
| S1, S5, S10, S18 | Tabelas e colunas novas, vazias ou nulas; nenhum ecrã as usa | `integration` completo + auditoria de migrações | — |
| S2, S6, S7, S9, S11, S13, S14, S17, S19 a S21 | Sem regras, limites nem grupos o snapshot é igual (F4-R42). Os limites ficam nulos em todas as escolas até ao S8 | `fast --scope backend -- -k scheduler`; `critical --scope backend`; medição local no S7 e no S17 | — |
| S3 | Endpoints novos; só aceita os tipos que o motor cumpre | `integration -- -k "school_rules or preflight or progression"` | — |
| S4 | Backend em `main`; sem regras a lista está vazia | `npm run verify:checks`; `e2e --project app -- -g "regras"` | `config/rules.spec.js`: criar férias com datas, ver as aulas afetadas, copiar, desligar |
| S8 | Desligado nas escolas atuais | `npm run verify:checks`; `integration -- -k "class_hour or progression or foundation"` | `config/class-hours.spec.js`: ligar 7 e 35, dois turnos de almoço, gerar e ver uma exceção |
| S12, S15 | Disciplinas e salas sem marcas ficam como hoje | `npm run verify:checks` | `config/rules.spec.js`: marcar tecnológicas e criar horas de um professor. `config/room-rules.spec.js`: sala reservada e sala obrigatória com exceção |
| S16 | Escolas atuais: Ignorar | `fast --scope backend -- -k scheduler` + medição local | — |
| S22, S23 | Sem grupos nada se guarda nem se mostra | `integration -- -k "group_lessons or proposal"`; `npm run verify:checks` | `config/groups.spec.js`: grupo impossível, tirar uma turma da ligação, guardar |
| S24, S25 | Tabela sem ecrã; as linhas já passaram para `school_rule` | `integration` completo + auditoria de migrações | `scheduler/generation.spec.js` com a regra nova |
| S26 | Script local e documentação | `fast --scope backend -- tests/unit/test_school_acceptance_phase4.py`; `git diff --check` + links | — |

## Rastreabilidade

| Decisão, invariante ou risco | Slices |
| :--- | :--- |
| F4-D01 a D09 | S5, S6, S7, S8; S16 (D08, equilíbrio); S21 (D04) |
| F4-D10 a D16, D44 | S10, S11, S12; S16 (D15). D16 e D44: fora da fase até haver resposta (A03) |
| F4-D17 a D26 | S1, S2, S3, S4; S9 (D26) |
| F4-D27 a D34 | S10, S14, S15 |
| F4-D35 a D43 | S18 a S23; S13 (D41, D42); S9 (D43) |
| F4-I01 a I07 | S2 (I02, I03, I05 a I07); S6, S9, S11, S14 (I01, I04) |
| W01 a W27 | A coluna "Comportamento" de cada slice; W26 em todos |
| F4-R01 a R48 | A coluna "Teste primeiro" de cada slice. R28 mede-se no S7 e no S26: termina em 900 s ou menos, com pico do worker até 1 GiB |

## Aceitação com dados reais

Corre no fecho do grupo 7 (`S26`), localmente e nunca em CI, com `backend/scripts/school_acceptance.py --handover-dir <caminho> --phase 4`. Cumpre os 7 pontos de [PHASE_4_SCHEDULE_RULES.md](PHASE_4_SCHEDULE_RULES.md#verification-procedure). Além deles:

1. A primeira corrida começa no fim do **grupo 2**, só com os limites e os turnos de almoço, e repete-se no fim de cada grupo com as regras já possíveis. Os defeitos do motor aparecem cedo.
2. Regras esperadas: 77, das quais 1 fica de fora (F4-D44). As 3 reuniões e a margem geral usam a fase 3. As outras 72 criam-se no ecrã Regras, nas disciplinas ou em `/config`. No grupo com alunos de várias turmas, a turma sozinha que partilha o professor fica fora da ligação (F4-D38).
3. O verificador independente usa as horas reais e as marcas de cada edifício. Comparar com a fase 3: 21 678 horas colocadas na ronda 2, 586 s e 267 s, 523 MiB. Um valor pior do que o tempo ou a memória atuais para a fase.

## Related Documents

- [Programa](README.md)
- [Fase 4 — Regras do horário](PHASE_4_SCHEDULE_RULES.md)
- [Command Reference](../00_getting_started/COMMAND_REFERENCE.md#verification-by-change-type)
