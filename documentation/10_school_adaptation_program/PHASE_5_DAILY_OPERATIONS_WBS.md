# WBS — Fase 5, Dia a dia da direção

## Purpose

Decompõe [PHASE_5_DAILY_OPERATIONS.md](PHASE_5_DAILY_OPERATIONS.md) em slices. As decisões `F5-D`, os invariantes `F5-I` e os riscos `F5-R01` a `F5-R22` vivem nesse documento.
Este WBS confirma a passagem da fase 4, regista as medições que decidiram o desenho, acrescenta as decisões `W01` a `W20` e os riscos `F5-R23` a `F5-R44`.

**Base:** `main` em `a1489ef6`, última migração `0025_drop_constraint`. Sem pull requests abertos em conflito: apenas Dependabot e três documentos antigos (#129, #130, #142).

## Intended Reader

O pro que implementa, os agentes light e o revisor.

## Prerequisites

O sim do responsável às decisões marcadas com **(vê-se)**. Ler primeiro o documento da fase.

## Passagem da fase 4

Confirmada no código em `a1489ef6`. `D/` = `backend/app/scheduler/domain/`, `I/` = `backend/app/scheduler/infrastructure/`.

| Contrato | Onde está | O que falta para a fase 5 |
| :--- | :--- | :--- |
| `C02` | `SchedulerLessonV1.teacher_id`, obrigatório | Nada |
| `C07` | `capacity.rooms_for(snapshot, assignment, period)` | Nada |
| `C08` | `school_rule`, `rule_translation.translate_rules`, `SchoolRuleSet` | Nada |
| `C09` numa só aula | `lesson_violations` | Numa aula mexida à mão ignoram-se `EDITABLE_WINDOW_VIOLATION` e `SLICE_MISMATCH`, como faz `day_swap.py`. O passado verifica-se à parte, porque o primeiro código mistura "já começou" com "dentro da janela" (`W02`). |
| `C09` no dia e na semana | `day_rule_breaches`, que chama `day_violations`, `week_violations`, `block_violations` e os limites do professor | Não conta o dia curto. A edição à mão tem de o contar, senão aceita o que `validate_candidate` recusa (F5-R25). |
| Professor, turma ou sala ocupados | Só dentro de `validate_candidate` e em `day_swap._clashes` (privada) | Passar `_clashes`, `_out_of_order` e `_rooms` para funções públicas, com um só dono (S8) |
| `C09` nas substituições | **Não é usada.** `I/occurrences.py` tem a sua própria versão de cada regra, sobre linhas da base | Tirar de lá as regras puras (S1, S2) e acrescentar os blocos (S3) |

## Medições antes de decidir

Feitas a 26 de dezembro de 2026, em bases descartáveis: o ano real de 36 turmas (ensaio da fase 4, com todas as regras) e uma cópia local de 48 turmas com 50 448 aulas.

| O quê | 36 turmas | 48 turmas | Conclusão |
| :--- | :--- | :--- | :--- |
| Guardar mudando no lugar (uma aula e as fatias da sua atribuição) | 0,14 s | 0,65 s | `W03` |
| Guardar copiando a versão inteira | 16 s e +8 MB | 12 s e +22 MB por cada edição | Rejeitado |
| `load_snapshot` do ano inteiro | 10,4 s | 13,6 s a 22,4 s | Não serve para responder a um toque |
| Sítios de uma aula numa semana, com o carregamento reduzido (`W04`) | mediana 1,18 s, pior 1,42 s | mediana 1,43 s, pior 1,85 s | Cumpre F5-R22 |
| Respostas iguais às do ano inteiro | 2147 em 2147 posições | 156 em 156 posições | O carregamento reduzido não muda a decisão |
| Aulas sem nenhum sítio na própria semana | 63 em 82 aulas; dessas, 8 em 32 têm um nas três semanas seguintes | 8 em 10 | `W08` |
| Sugestões de substituto para uma semana de um professor | 34 aulas: 31 s e 22 294 consultas | 32 aulas: 46 s e 10 560 consultas | S2 antes da falta de vários dias |

## Decisões do plano

| ID | Decisão | Razão |
| :--- | :--- | :--- |
| W01 | Os substitutos passam a ser julgados por funções puras em `D/substitution.py`, sobre factos lidos uma vez para todos os candidatos em `I/substitute_facts.py`. Traduzir as regras da escola (`translate_rules`) fica em `I/`: o domínio recebe os efeitos já traduzidos. | F5-D21. O domínio não importa a infraestrutura. 330 consultas por aula tornam o lote impossível. |
| W02 | A edição à mão tem um só juiz, `D/manual_edit.py`: `lesson_violations`, `clashes`, `day_rule_breaches` no dia de origem e no de destino, a ordem das unidades (com a regra da aula parcial, que é sempre a última) e as horas por dar: criar acima delas é recusado. Aceita quando nenhuma conta sobe. Um dia curto novo impede mover e criar, e só avisa ao remover. A aula muda para um tempo com a mesma duração. O pedido dos sítios e a gravação chamam a mesma função. | F5-I01, F5-D10. O dia curto não usa as exceções do fim do ano de `validate_candidate`: a edição é mais exigente, e F5-R05 compara tudo menos isso. Segunda exceção: remover, e desfazer uma remoção, podem deixar uma aula parcial numa atribuição com horas por colocar. A geração seguinte completa-as. |
| W03 | Muda-se a versão ativa no lugar. Mover é `UPDATE` da data, horas e sala. Remover é `DELETE`. Criar é `INSERT`. O antes e o depois ficam em `scheduler_state_version_events`, por `record_scheduler_change` com `entity_type="SCHEDULE_LESSON"` e `entity_id` = `stable_key`. `metadata_json` leva o `version_id`: a tabela não o tem e a `stable_key` repete-se entre versões. | Essa tabela já é só de acréscimo, já guarda autor e data, e a mesma chamada bloqueia o estado do ano e aumenta a revisão (F5-I06). Não é precisa outra tabela. Cerca de 40 funções leem aulas publicadas e a maioria não filtra aulas retiradas: apagar evita mudar todas. |
| W04 | `load_snapshot` ganha `scope`: as aulas e os tempos das duas semanas inteiras em causa (segunda a domingo), mais todas as aulas da atribuição, das que a antecedem e da mesma concentração. As aulas de grupo publicadas entram como factos fixos: não se chama `plan_groups` nem `unreservable_debt_assignments`. Sem `scope` tudo fica igual. Um snapshot reduzido nunca publica nem gera. | F5-R22. |
| W05 | Migração `0027`: a aplicação só tem `SELECT` e `INSERT` nas aulas publicadas. Passa a ter `UPDATE (school_date, starts_at, ends_at, room_id)` e `DELETE` em `scheduler_lesson_v1`, e `DELETE` em `scheduler_lesson_slice_v1`. `source_lesson_id` passa a `ON DELETE SET NULL (source_lesson_id)`, porque uma proposta antiga pode apontar para a aula removida. | O mínimo para `W03`. O professor, a turma e a duração de uma aula publicada continuam imutáveis. As reservas já têm `DELETE` desde a `0011`. |
| W06 **(vê-se)** | Não se mexe à mão numa aula que já começou, que tem qualquer registo (mesmo uma falta anulada), numa aula de grupo ou numa aula com hora marcada numa regra. O ecrã diz porquê. As aulas de grupo e as de hora marcada mudam-se em **Regras**. | F5-D12, F5-I05. Restringe F5-D15: a geração seguinte voltava a escolher a hora do grupo e desfazia a mudança. |
| W07 | Uma aula conjunta muda em todas as turmas de uma vez. Uma aula com recuperação de dívida pode mover-se. Ao remover, apagam-se por esta ordem as reservas, as fatias e a aula; a reserva fica no "antes" e desfazer volta a criá-la, até ao crédito da aula e à dívida ainda aberta. Uma aula nova recupera primeiro a dívida que nenhuma aula recupera. | F5-D15, F5-I02. |
| W08 **(vê-se)** | Sem sítio livre, o ecrã diz porquê (turma ocupada, professor ocupado, almoço), deixa ver outra semana e oferece **Retirar**. Não se constrói a troca direta de duas aulas. | Três em cada quatro aulas não têm sítio na própria semana, e só 4 em 31 dessas aulas tinham uma troca possível. |
| W09 | Depois de mexer, as fatias de módulo da atribuição recalculam-se com `project_module_slices(require_complete=False)`, e o "por colocar" (`scheduler_version_unplaced_v1`) com `project_unplaced_modules`: uma linha por atribuição, com a chave da unidade, igual em todas as turmas de uma aula conjunta. A causa de uma hora removida é `REMOVED_BY_HAND`. | F5-I02, F5-I09. |
| W10 | Ordem dos bloqueios: estado do ano, depois versão, depois aulas. O pedido leva a linha da aula (`lesson_id`, que muda a cada aprovação), a hora e a sala que o ecrã mostrava: se já não forem essas, `409` com o estado atual. Um registo ou uma falta que esperou por uma edição da mesma aula também recebe `409`. | F5-I07, F5-R12, F5-R13. |
| W11 | Desfazer é uma edição nova com o antes e o depois trocados, e passa pelo mesmo juiz. Só a última edição de cada aula, na versão ativa. | F5-D16. |
| W12 **(vê-se)** | Avisos que não impedem: professor em Adicionais, turma com furo novo, sala diferente da preferida, dia curto ao remover, e alunos de um grupo acima do máximo diário. | F5-D17. O último trata o risco que a fase 4 deixou: o gerador não muda, a edição avisa e a aceitação confirma que nenhum dia passa das 7 horas. |
| W13 **(vê-se)** | A falta de vários dias aceita até 31 dias. Acima de 5 dias de aulas mostra o atalho para uma regra com datas. | F5-D06. Um mês cabe no tempo de resposta. |
| W14 | A pré-visualização da falta corre o caminho real dentro de um `SAVEPOINT` e desfaz. As sugestões seguintes contam com as anteriores, por isso os factos atualizam-se depois de cada aula. Uma aula com registo não se toca: lê-se antes de chamar `record_lesson_log`, que desfaria uma aula dada. Confirmar repete o cálculo e compara a impressão digital: se mudou, `409` e nada se grava. | O que se vê é o que se grava. F5-R02, F5-I04. |
| W15 **(vê-se)** | Cada aula do lote fica com substituto, por repor (dívida) ou por decidir. Uma aula por decidir impede gerar até haver decisão, como hoje. | F5-D05. |
| W16 | Outro professor da mesma disciplina pode substituir quando tem módulos seus nessa turma por dar. A dívida fica no professor do módulo em falta, como hoje. | F5-D20, F5-R14. |
| W17 | Ordem das sugestões: mais horas em falta da turma na disciplina do substituto (por colocar + dívida), depois quem já tem aulas nesse dia, depois quem não está em Adicionais, depois o nome. A razão aparece por escrito. Os factos da semana passam a guardar a marca (`score`), que hoje se perde. | F5-D22 com dados que já existem. Hoje a ordem é a da base de dados. |
| W18 | Uma troca de dia (`SWAP_DAY`) escolhe, entre as posições com o mesmo número de aulas, a que abre menos furos. O furo que sobrar aparece nas **Exceções** da proposta, com turma e data. | Risco da fase 4. Depois do grupo 4, a direção tapa-o com **Criar aula**. |
| W19 **(vê-se)** | Salas livres: a sala de uma aula **por repor** aparece livre; a de uma aula **por decidir** continua ocupada. Só entram edifícios com grelha própria. Num dia sem aulas a página diz isso e não lista salas. Pode escolher-se de hoje a 14 dias. | F5-D27 a D29. |
| W20 | Migração `0028`: `free_rooms_enabled`, `free_rooms_token` e a função `app_security.resolve_free_rooms_organization`, com as permissões da `0010` e o limite de 300 pedidos por minuto. `app_security.deactivate_organization` passa a desligar também este link. | F5-D25, D26. Um link próprio: quem recebe o das salas não vê os horários. |

## Regras puras que saem dos ficheiros grandes

`I/occurrences.py` tem 4 511 linhas e `I/operations.py` 2 489. Só sai o que a fase usa. O resto fica como está.

| Sai de | O quê | Para | Slice |
| :--- | :--- | :--- | :--- |
| `occurrences.py` | `_is_activity`, `_substitute_room`, `_teacher_week_meetings`, `_school_rule_exclusions`, `_teacher_limit_exclusions`, `_role_margin`, `_role_meeting_exclusions` e as classes de factos `_SubstituteWeekContext`, `_WeekGridBlock`, `_RoomFact`. Já não leem a base, mas recebem modelos: passam a receber valores | `D/substitution.py` | S1 |
| `occurrences.py` | `_substitute_week_context` e as leituras por candidato de `_availability_exclusions`, `_subject_rule_exclusions`, `_travel_exclusions`, `_substitute_exclusions` e das aulas conjuntas. As decisões passam para `D/substitution.py` | `I/substitute_facts.py` | S2 |
| `day_swap.py` | `_clashes`, `_out_of_order`, `_rooms` | `D/manual_edit.py` importa-as já públicas | S8 |

## Inventário acrescentado

| Ficheiro | Porque muda | Slice |
| :--- | :--- | :--- |
| `services/meeting_service.py` (`_compute_impact`), `features/roles/MeetingsSection.jsx` | O efeito de uma reunião não mostra as aulas de grupo | S4 |
| `D/rule_shortfalls.py` (`schedule_exceptions`), `DraftPanel.jsx` | Tempo livre aberto por uma troca de dia | S7 |
| `D/candidate.py` (`rooms_in_shared_use`) | Compara cada aula com todas as da sala no ano: agrupar por dia | S9 |
| `alembic 0010`, `services/settings_service.py`, `endpoints/org_settings.py`, `backend/scripts/privacy.py`, `_worker.js`, `nginx.conf`, `nginx.ci.conf`, `App.jsx`, `securityHeaders.test.js` | Modelo do link público, a repetir para as salas | S16, S17 |

`DraftPanel.jsx` é o único ecrã que mostra a causa de uma hora por colocar. `_room_fits_substitute` já não existe: a sala do substituto é `_substitute_room`. As faltas passam por `record_lesson_log`, que não faz `commit`: cabe numa só transação.

## Riscos novos

| ID | Perigo | Cenário | Resultado exato |
| :--- | :--- | :--- | :--- |
| F5-R23 | Consultas | Sugestões de uma aula com 7 candidatos e com 14 | O mesmo número de consultas |
| F5-R24 | Tempo do lote | Pré-visualizar 11 aulas; 32 aulas, no ano real | Até 3 s; até 8 s |
| F5-R25 | Dia curto | Mover a aula que deixa a turma abaixo do mínimo do dia | Recusado, razão "dia curto"; `validate_candidate` também recusa |
| F5-R26 | Carregamento reduzido | 200 posições ao acaso, com e sem `scope` | Respostas iguais nas 200 |
| F5-R27 | Janela | Mover uma aula de amanhã, dentro da janela de estabilidade | Aceite; a geração seguinte mantém-na na hora nova |
| F5-R28 | Aula com registo | Mover ou remover uma aula com falta anulada | `409`, razão "já tem registo"; nada muda |
| F5-R29 | Conjunta | Mover uma aula de 3 turmas quando uma está ocupada | Recusado nas 3 |
| F5-R30 | Proposta por aprovar | Remover uma aula que é origem de uma aula da proposta | Remove; a proposta fica `STALE`; aprovar dá `409` |
| F5-R31 | Dívida | Remover uma aula com reserva de 60 minutos, e desfazer | A dívida fica aberta sem reserva; depois volta a ter 60 reservados |
| F5-R32 | Desfazer tarde | Desfazer quando a hora antiga já está ocupada | `409` com a razão; nada muda |
| F5-R33 | Permissões | A aplicação tenta mudar `teacher_id` ou `credit_minutes` de uma aula publicada | A base recusa |
| F5-R34 | Horas parciais | Criar uma aula de 50 minutos com 30 por dar | Crédito 30 e é a última da atribuição; noutra posição, recusada |
| F5-R35 | Estágio | Criar, mover ou remover para um dia da turma em FCT | Criar e mover: recusado, "fora do calendário" (ensaio 2 de HO-03) |
| F5-R36 | Edifícios | Dois edifícios com horas diferentes, professor nos dois | Só aparecem sítios da grelha da turma nesse dia; viagem respeitada |
| F5-R37 | Falta no passado | Falta de ontem, numa aula contada automaticamente | O crédito é revertido uma vez; uma aula marcada "dada" por uma pessoa mantém-se e aparece assinalada |
| F5-R38 | Aula de grupo | Falta de um professor com uma aula de grupo na semana | Aparece na lista com a nota "sem registo de falta"; não cria registo |
| F5-R39 | Sugestões em cadeia | Substituto com 1 hora livre na semana e 2 aulas no lote | Sugerido na primeira, excluído na segunda |
| F5-R40 | Blocos | Substituto cuja disciplina passaria o máximo de tempos seguidos ou por dia | Excluído, com a razão |
| F5-R41 | Mesma disciplina, conjunta | Professor B com módulos próprios numa só das 2 turmas | Excluído em conjunto |
| F5-R42 | Reunião | Reunião à hora de uma aula de grupo | O efeito mostra a aula de grupo |
| F5-R43 | Troca de dia | Duas posições possíveis, uma abre um furo | Escolhe a outra; se só houver a que abre, aparece nas Exceções |
| F5-R44 | Link das salas | O link dos horários na página das salas, e o contrário | Indisponível nos dois casos |

Os testes com edifícios seguem a [regra da fase 4](PHASE_4_SCHEDULE_RULES_WBS.md#regra-dos-testes-com-edifícios): horas diferentes em cada edifício e um professor nos dois.

## Slices

Caminhos relativos a `backend/app/`, `backend/tests/` e `frontend/src/`; `endpoints/` é `api/v1/endpoints/`, `e2e/`, `public/` e `nginx*` estão em `frontend/`, as migrações em `backend/alembic/versions/`, `school_acceptance*.py` e `privacy.py` em `backend/scripts/`, e `test-plan.mjs` em `scripts/`. Testes de base de dados em `integration/committed/`. Cada slice atualiza o guia da sua área quando muda um contrato.

| ID | Grupo | Comportamento | Write set | Teste primeiro | Prova | Depende | Tam. |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| S1 | 1 | As regras puras dos substitutos saem para o domínio. Nada muda no ecrã | `D/substitution.py`, `I/occurrences.py`, `critical_selection.py`, `critical_manifest.json` | R15 a R17 sem base de dados em `unit/test_substitution_v1.py` | `integration -- -k "occurrences or roles_meetings or school_rules"` | — | M |
| S2 | 1 | Factos lidos uma vez para todos os candidatos | `I/substitute_facts.py`, `D/substitution.py`, `I/occurrences.py` | R23 em `test_substitute_facts.py` | `integration -- -k "occurrences or substitute or roles_meetings or school_rules"` | S1 | M |
| S3 | 1 | Mesma disciplina com módulo próprio, blocos, ordem e razão das sugestões (`W16`, `W17`) | `D/substitution.py`, `I/substitute_facts.py`, `I/occurrences.py`, `schemas.py`, `pages/Occurrences.jsx`, `e2e/operations/weekly-operations.spec.js`, `test_module_teacher_engine.py` e `test_module_teacher_change.py` (provam a recusa de hoje), `OCCURRENCES_AND_SUBSTITUTIONS.md` | R14, R40, R41 em `unit/test_substitution_v1.py` e `test_substitute_ranking.py` | `integration -- -k "occurrences or substitute or module_teacher"`; `e2e --project app -- -g "substitu"` | S2 | M |
| S4 | 1 | O efeito de uma reunião mostra as aulas de grupo | `services/meeting_service.py`, `schemas.py` (`MeetingChangePreviewRead`), `features/roles/MeetingsSection.jsx` | R42 em `test_roles_meetings_api.py` | `integration -- -k roles_meetings`; `npm run verify:checks` | — | S |
| S5 | 2 | API da falta de vários dias: pré-visualizar e gravar (`W13` a `W15`) | `I/absence_period.py`, `endpoints/occurrences.py`, `schemas.py` | R01 a R03, R24, R37 a R39 em `test_absence_period_api.py` | `integration -- -k "absence_period or occurrences"` | Grupo 1 | M |
| S6 | 2 | Ecrã **Registar falta**, em Faltas e no horário do professor | `features/operations/AbsencePeriod.jsx`, `features/operations/data.js`, `pages/Occurrences.jsx`, `pages/Schedules.jsx`, `features/tutorial/`, `e2e/operations/absence-period.spec.js` | `AbsencePeriod.test.jsx` | `npm run verify:checks`; `e2e --project app -- -g "registar falta"` | S5 | M |
| S7 | 2 | `[MOTOR]` A troca de dia evita furos e mostra os que ficam (`W18`) | `D/day_swap.py`, `D/rule_shortfalls.py`, `components/schedules/DraftPanel.jsx` | R43 em `unit/test_scheduler_day_swap_v1.py`, com verificação aleatória | `fast --scope backend -- -k "day_swap or shortfalls or schedule_exceptions or short_block or class_hours"` | — | M |
| S8 | 3 | `[MOTOR]` O juiz da edição à mão, puro (`W02`, `W06`, `W12`) | `D/manual_edit.py`, `D/day_swap.py`, `critical_selection.py`, `critical_manifest.json` | **R05**, depois R04, R06, R07, R25, R29, R34 a R36 em `unit/test_manual_edit_v1.py` | `fast --scope backend -- -k "manual_edit or day_swap"` | Grupo 2 | M |
| S9 | 3 | `[MOTOR]` Carregamento reduzido e pedido dos sítios de uma aula (`W04`) | `I/snapshot.py`, `D/candidate.py`, `I/manual_edit.py`, `endpoints/lesson_edits.py`, `api/api.py`, `schemas.py`, `core/error_catalog.py`, `scripts/test-plan.mjs` | R22, R26 em `test_lesson_places_api.py` | `integration -- -k "lesson_places or snapshot"`; medição local | S8 | M |
| S10 | 3 | Migração `0027`; mover e desfazer (`W03`, `W05`, `W10`, `W11`) | `0027_manual_lesson_edits.py`, `I/models.py`, `I/manual_edit.py`, `endpoints/lesson_edits.py`, `schemas.py`, `core/error_catalog.py`, `test_scheduler_v1_baseline.py` (as permissões de hoje) | R11 a R13, R27, R28, R32, R33 em `test_lesson_move_api.py` | `integration` completo + auditoria de migrações | S9 | M |
| S11 | 3 | Criar e remover, com as horas por colocar (`W07`, `W09`) | `I/manual_edit.py`, `endpoints/lesson_edits.py`, `schemas.py`, `core/error_catalog.py` | R08 a R10, R21, R30, R31, R34 em `test_lesson_create_remove_api.py` | `integration -- -k "lesson_create or lesson_move or planned_credit or progression"` | S10 | M |
| S12 | 4 | Ecrã: **Mover**, com sítios e razões, por toque, rato e teclado | `components/schedules/LessonPlaces.jsx`, `components/WeekGrid.jsx`, `components/LessonLogModal.jsx`, `pages/Schedules.jsx`, `features/scheduling/data.js`, `styles/week-grid.css`, `e2e/scheduler/manual-edit.spec.js` | `LessonPlaces.test.jsx` | `npm run verify:checks`; `e2e --project app -- -g "mover aula"` | Grupo 3 | M |
| S13 | 4 | Ecrã: **Criar aula** numa hora vazia, **Remover**, histórico e **Desfazer** | `components/schedules/CreateLessonModal.jsx`, `LessonHistory.jsx`, `DraftPanel.jsx` (nome da causa), os de S12, `features/tutorial/` | `CreateLessonModal.test.jsx` | `npm run verify:checks`; `e2e --project app -- -g "criar aula"` | S12 | M |
| S14 | 4 | Aceitação local `--phase 5`: falta de uma semana, 10 mudanças, 3 aulas criadas e 3 removidas, validador e atualização | `scripts/school_acceptance.py`, `school_acceptance_phase5.py` | `unit/test_school_acceptance_phase5.py` | `fast --scope backend -- tests/unit/test_school_acceptance_phase5.py` + aceitação local | Grupo 3 | M |
| S15 | 5 | Horário por **sala** (F5-D24) | `I/operations.py` (`week_schedule`: aulas, substituições e grupos), `I/group_lessons.py`, `endpoints/schedule.py` (só a direção filtra por sala), `features/scheduling/data.js`, `pages/Schedules.jsx`, `components/WeekGrid.jsx`, `e2e/scheduler/manual-edit.spec.js` | `test_week_schedule_room.py` | `integration -- -k "week_schedule or scheduler_v1_operations"`; `e2e --project app -- -g "horário por sala"` | Grupo 4 | M |
| S16 | 5 | Migração `0028`; salas livres e o seu link; secção em `/config` (`W19`, `W20`) | `0028_free_rooms_link.py`, `models.py`, `schemas.py`, `D/free_rooms.py`, `services/free_rooms_service.py`, `services/settings_service.py`, `endpoints/free_rooms.py`, `endpoints/org_settings.py`, `api/api.py`, `scripts/privacy.py`, `core/error_catalog.py`, `features/schoolConfig/`, `pages/SchoolConfig.jsx`, `scripts/test-plan.mjs` | R18 a R20, R44 em `unit/test_free_rooms.py` e `test_free_rooms_api.py`; `contracts/test_rls_database_policies.py`; `SchoolConfigFreeRooms.test.jsx` | `integration` completo + auditoria de migrações | — | M |
| S17 | 5 | Página pública `/salas-livres/:token` | `pages/FreeRooms.jsx`, `features/freeRooms/`, `App.jsx`, `public/_worker.js`, `nginx.conf`, `nginx.ci.conf`, `e2e/public-timetable/free-rooms.spec.js` | `FreeRooms.test.jsx`, `AppRoutes.test.jsx`, `securityHeaders.test.js` | `npm run verify:checks`; `e2e --project app -- -g "salas livres"` | S16 | M |
| S18 | 5 | Fecho: aceitação completa, guias, Glossário e nota de passagem | `school_acceptance_phase5.py`, guias de `04`, `05`, `06`, `GLOSSARY.md`, `PHASE_5_DAILY_OPERATIONS.md` | — | Aceitação local; `git diff --check` + links | S14, S17 | S |

## Lanes

| Grupo | Lanes | Ficheiros quentes |
| :--- | :--- | :--- |
| 1 | A: S1 → S2 → S3. B: S4, ao lado de S1 | `occurrences.py`: só A. `schemas.py`: S4 antes de S3 |
| 2 | A: S5 → S6. B: S7 | Sem ficheiros comuns |
| 3 | S8 → S9 → S10 → S11 | `I/manual_edit.py`, `schemas.py`: um slice de cada vez |
| 4 | A: S12 → S13. B: S14 | `WeekGrid.jsx`, `Schedules.jsx`: só A |
| 5 | A: S15. B: S16 → S17. S18 no fim | `test-plan.mjs`, `schemas.py`: só B |

Os slices são passos internos: cada funcionalidade junta até quatro e é um pull request, como diz [cronos-implement](../../.agents/skills/cronos-implement/SKILL.md). A primeira é S5 com S6, a falta de vários dias.

## Provas por slice

| Slice | Seguro em produção porque | Prova local antes do PR | Cenário E2E |
| :--- | :--- | :--- | :--- |
| S1, S2 | As mesmas respostas, com menos consultas | `integration -- -k "occurrences or joint_lesson or roles_meetings or school_rules"`; `critical --scope backend` | — |
| S3 | Só acrescenta candidatos e muda a ordem | A mesma | `operations/weekly-operations.spec.js`: aceitar um colega da mesma disciplina e ler a razão |
| S4 | Lista só informativa | `integration -- -k roles_meetings`; `npm run verify:checks` | — |
| S5 | Endpoints novos sem ecrã | `integration -- -k "absence_period or occurrences or planned_credit"` | — |
| S6 | Backend em `main` | `npm run verify:checks` | `operations/absence-period.spec.js`: uma semana, aceitar sugestões em até 6 cliques; depois decidir uma aula |
| S7 | Sem trocas de dia o resultado é igual | `fast --scope backend -- -k scheduler`; `critical --scope backend` | — |
| S8, S9 | Domínio e um pedido só de leitura, sem ecrã. Sem `scope` o snapshot é igual | `fast --scope backend -- -k scheduler`; `critical --scope backend`; `integration -- -k snapshot` | — |
| S10, S11 | Endpoints novos sem ecrã; permissões mínimas | `integration` completo + auditoria de migrações | — |
| S12, S13 | Backend em `main` | `npm run verify:checks`; `e2e --project app -- -g "aula"` | `scheduler/manual-edit.spec.js`: mover com teclado, ler uma razão, criar, remover, desfazer |
| S14, S18 | Script local e documentação | `fast --scope backend -- tests/unit/test_school_acceptance_phase5.py` | — |
| S15 | Um seletor a mais; turma e professor ficam iguais | `integration -- -k week_schedule`; `npm run verify:checks` | `scheduler/manual-edit.spec.js`: abrir a sala da aula movida |
| S16 | Nasce desligado | `integration` completo + auditoria de migrações | — |
| S17 | Sem link ligado, a página diz que não está disponível | `npm run verify:checks` | `public-timetable/free-rooms.spec.js`: ligar, abrir sem sessão em ecrã de telemóvel, renovar o link |

## Rastreabilidade

| Decisão, invariante ou risco | Slices |
| :--- | :--- |
| F5-D01 a D08 | S5, S6 |
| F5-D09 a D18 | S8 a S13 (D13 a D15 em S11 e S13) |
| F5-D19 a D23 | S1 a S3. D19, D21 e D23 já existem: S1 prova que se mantêm |
| F5-D24 a D30 | S15 (D24), S16 e S17 |
| F5-I01 a I09 | S8 (I01), S10 e S11 (I02, I03, I05 a I07, I09), S5 (I04), S16 (I08) |
| F5-R01 a R44 | A coluna "Teste primeiro" de cada slice |

## Aceitação com dados reais

Corre localmente e nunca em CI, com `backend/scripts/school_acceptance.py --handover-dir <caminho> --phase 5`. Cumpre os 6 pontos de [PHASE_5_DAILY_OPERATIONS.md](PHASE_5_DAILY_OPERATIONS.md#verification-procedure). Além deles:

1. A primeira corrida é no `S14`, logo que o script tem a primeira versão, ao lado da revisão. A segunda é no `S18`.
2. O verificador independente repete as contas sem chamar `D/manual_edit.py`: conflitos, horas por turma e módulo, viagem, almoço, e nenhum aluno de grupo acima das 7 horas.
3. Comparar com a fase 4: 20 117 e 21 139 horas colocadas, 492 s e 361 s, aprovar em 6 s e 31 s, 633 MiB, 498 h de furos e nenhum dia com dois. Um valor pior do que o tempo ou a memória atuais para a fase.
4. Medidas novas: sugestões de uma semana (hoje 31 s para 34 aulas), sítios de uma aula (até 2 s), gravar uma edição (até 3 s) e cliques da falta de uma semana (até 6).

## Related Documents

- [Programa](README.md)
- [Fase 5 — Dia a dia da direção](PHASE_5_DAILY_OPERATIONS.md)
- [Command Reference](../00_getting_started/COMMAND_REFERENCE.md#verification-by-change-type)
