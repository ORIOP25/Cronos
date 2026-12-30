# Fase 5 — Dia a dia da direção

## Purpose

A direção resolve os imprevistos no próprio dia, sem gerar o ano outra vez: regista uma falta de vários dias, escolhe substitutos, mexe numa aula e encontra uma sala livre.
**Mudanças:** M25–M29. **Programa:** [README](README.md). **Slices:** [WBS](PHASE_5_DAILY_OPERATIONS_WBS.md).

## Intended Reader

O pro que implementa a fase 5.

## Prerequisites

- Fase 4 fechada. C02, C07, C08 e C09 confirmados em `a1489ef6`: ver [Passagem da fase 4](PHASE_5_DAILY_OPERATIONS_WBS.md#passagem-da-fase-4). As substituições ainda não usam C09.
- Ler antes: [Occurrences and Substitutions](../04_operational_features/OCCURRENCES_AND_SUBSTITUTIONS.md), [Lesson Execution](../04_operational_features/LESSON_EXECUTION.md), [Public Class Timetable](../02_domain_model/PUBLIC_CLASS_TIMETABLE_TECH_SPEC.md), [Repository Map](../00_getting_started/REPOSITORY_MAP.md#lesson-logs-occurrences-and-substitutions).
- Skills: `cronos-operations`, `cronos-backend`, `cronos-scheduler`, `cronos-frontend`.

### Leitura do handover

| Documento | Secção | Para |
| :--- | :--- | :--- |
| HO-01 | "Motor, validação e autonomia", último parágrafo | Edição à mão, vistas, salas livres |
| HO-03 | EDI-01, EDI-02, REG-04 a REG-07, UX-02 a UX-05; ensaio 2 | Aceitação |

O handover não fala de faltas nem de substituições. São do Cronos, e o responsável confirmou-as com o professor (G09).

## What the System Does

Origem: **(G)** responsável, **(H)** handover, **(T)** proposta técnica.

### Falta de um professor (M25)

| ID | Decisão |
| :--- | :--- |
| F5-D01 | (G) Os professores não usam o Cronos nesta etapa. É a direção que regista as faltas. |
| F5-D02 | (G) Um só passo: escolher o professor, o primeiro e o último dia, e confirmar. Hoje regista-se aula a aula. |
| F5-D03 | (T) Pode indicar-se também a hora, para faltas de meio dia. Por omissão é o dia inteiro. |
| F5-D04 | (T) Depois de escolher, o ecrã mostra todas as aulas afetadas, por dia, com o substituto sugerido em cada uma. |
| F5-D05 | (T) A direção pode aceitar todas as sugestões, deixar todas por repor, ou decidir aula a aula. |
| F5-D06 | (T) Para uma ausência longa e conhecida, como férias, o ecrã sugere uma regra com datas (M20) em vez de faltas. Explica a diferença numa frase: a falta precisa de substituto, a regra refaz o horário. |
| F5-D07 | (T) Uma falta já registada na mesma aula mantém-se e aparece assinalada. |
| F5-D08 | (T) A entrada é um botão "Registar falta" em Faltas e no horário do professor. |

### Criar, mover e remover uma aula (M26)

| ID | Decisão |
| :--- | :--- |
| F5-D09 | (G) A direção pode criar, mover ou remover uma aula. Fica sempre dentro da grelha do edifício da turma. |
| F5-D10 | (H) Ao escolher uma aula, o Cronos mostra os sítios onde pode ficar. O servidor calcula-os e volta a verificar ao gravar. |
| F5-D11 | (H) Um sítio impossível diz porquê: professor ocupado, sala ocupada, regra, viagem, almoço. |
| F5-D12 | (T) Só se mexe em aulas futuras. Uma aula dada, com falta ou com substituição não se move. |
| F5-D13 | (T) Criar: a direção escolhe a turma e uma hora vazia. O Cronos propõe as disciplinas com horas por dar cujo professor está livre. Serve para tapar um furo. |
| F5-D14 | (T) Remover: as horas voltam a "por colocar" (C05). A geração seguinte encaixa-as. |
| F5-D15 | (T) Uma aula conjunta move-se e remove-se em todas as turmas, com aviso. Uma aula de grupo ou com hora marcada muda-se em Regras (`W06`). |
| F5-D16 | (T) A mudança vale logo, sem proposta. Guarda quem mudou, quando, o antes e o depois. Pode ser desfeita enquanto a aula for futura. |
| F5-D17 | (T) Uma regra obrigatória não se pode violar à mão. Uma preferência pode, com aviso. |
| F5-D18 | (T) A geração seguinte respeita as aulas mexidas à mão dentro do período protegido. Fora dele, trata-as como as outras. |

### Substituições (M27)

| ID | Decisão |
| :--- | :--- |
| F5-D19 | (G) Um substituto dá a sua própria disciplina ou módulo, e as horas contam para ele. É a regra de hoje. |
| F5-D20 | (T) Com um professor por módulo, outro professor da mesma disciplina passa a poder substituir, com o seu módulo. Hoje é recusado (`same_subject`). |
| F5-D21 | (T) As sugestões respeitam edifício, viagem, almoço, cargos, reuniões, regras com datas e horas semanais do professor. Já é assim desde a fase 4. Faltam os limites de blocos. |
| F5-D22 | (T) A ordem das sugestões: turmas mais atrasadas na disciplina do substituto, depois professores que já estão na escola nesse dia, depois quem está em Adicionais. |
| F5-D23 | (T) Uma hora de cargo não protegido pode ser usada para substituir, dentro da margem. Já é assim desde a fase 3. |

### Horário por sala e salas livres (M28, M29)

| ID | Decisão |
| :--- | :--- |
| F5-D24 | (H) Em Horários, a direção escolhe turma, professor ou **sala**. |
| F5-D25 | (G) Uma página pública, sem conta, mostra as salas livres. Cada escola liga ou desliga. Nasce desligada. |
| F5-D26 | (T) A página tem um link secreto, como o horário público, com o mesmo modo de renovar. |
| F5-D27 | (T) Mostra edifício, sala, lugares, computadores e as horas livres do dia escolhido. Nunca mostra quem a ocupa: nem turma, nem disciplina, nem professor. |
| F5-D28 | (T) Uma sala reservada ou interdita nunca aparece como livre. |
| F5-D29 | (T) As aulas mexidas, canceladas e substituídas contam no momento. Uma aula que fica por repor liberta a sala. Uma aula por decidir mantém-na ocupada. |
| F5-D30 | (T) Não se reservam salas nesta página. É só consulta. |

### Fora do âmbito

Avisos por email ou telemóvel. Reserva de salas. Faltas de alunos. Novidades na área do professor.

## Why the Behavior Exists

Um professor que falta uma semana são cerca de 11 registos à mão. E um furo inesperado obriga hoje a gerar o ano outra vez.

## Components and Ownership

### Inventário

Medido em `a1489ef6`. O que cada slice muda está no [WBS](PHASE_5_DAILY_OPERATIONS_WBS.md#slices).

| Área | Ficheiros | O que muda |
| :--- | :--- | :--- |
| Faltas | `infrastructure/occurrences.py` (`list_occurrences`, `update_occurrence`, `_decide_line`, `_decide_joint`, `cancel_occurrence`), `operations.py` (`record_lesson_log`), `endpoints/occurrences.py`, `schedule.py` | Registar e decidir em lote. Hoje a falta regista-se só no horário, aula a aula |
| Substitutos | `occurrences.py` (`_substitute_week_context`, `_substitute_exclusions`, `_substitute_room`, `get_substitute_recommendations`, `get_substitute_diagnostics`) | Regras puras para o domínio, factos lidos uma vez, blocos, mesma disciplina e ordem. Hoje não há ordem nenhuma |
| Blocos de substituição | `models.py` (`OperationalScheduleBlock`), `occurrences.py` (`_plan_substitution`) | Nada: já guarda sala, módulo e atribuição do substituto |
| Aulas publicadas | `infrastructure/models.py` (`SchedulerLessonV1`, `SchedulerLessonSliceV1`, `SchedulerVersionUnplacedV1`), `operations.py` (`week_schedule`), `snapshot.py` (`load_snapshot`, `load_version_lessons`) | Aulas criadas, movidas e removidas. Hoje a aplicação só tem permissão para ler e acrescentar |
| Regras reutilizadas | `domain/candidate_validation.py`, `capacity.py`, `day_swap.py`, `projection.py` | Só leitura, exceto duas funções de `day_swap.py` que passam a públicas |
| Histórico | `services/scheduler_state_service.py` (`record_scheduler_change`), tabela `scheduler_state_version_events` | Guarda o antes e o depois de cada edição |
| Público | `domain/public_timetable.py`, `services/public_timetable_service.py`, `endpoints/public_timetable.py`, `frontend/public/_worker.js`, `frontend/nginx.conf`, `frontend/nginx.ci.conf` | Modelo da segunda página pública |
| Interface | `pages/Occurrences.jsx`, `Schedules.jsx`, `components/WeekGrid.jsx`, `LessonLogModal.jsx`, `features/operations/data.js`, `features/scheduling/data.js`, `features/schoolConfig/PublicTimetableSection.jsx`, tutorial | Novas ações |

Os caminhos `infrastructure/` e `domain/` são relativos a `backend/app/scheduler/`.

### Como guardar uma mudança à mão

Confirmado com medição: muda-se a versão ativa no lugar. Copiar a versão inteira demora 16 s no ano real de 36 turmas (0,14 s no lugar) por cada edição e cresce a base de dados de cada vez.
O antes e o depois ficam em `scheduler_state_version_events`, que já é só de acréscimo. Uma aula removida sai da tabela, porque a maioria dos leitores não filtra aulas retiradas.
A migração `0027` dá à aplicação só as permissões de que precisa: mudar a data, as horas e a sala, e apagar.
Bloqueia-se primeiro o estado do ano letivo, depois a versão e as aulas, pela ordem que o motor já usa.

## Data or Request Flow

### Falta de vários dias

1. "Registar falta", professor, de, até.
2. O Cronos mostra as aulas e as sugestões. Nada está gravado.
3. "Aceitar sugestões" ou decisão aula a aula.
4. Grava tudo ou nada, numa transação.

### Mover uma aula

1. Carregar na aula e em "Mover".
2. A grelha mostra os sítios possíveis. Os outros ficam apagados, com a razão ao passar por cima ou ao tocar.
3. Escolher e confirmar. A grelha atualiza-se.

Arrastar pode existir, mas nunca é a única forma.

## Contracts and Invariants

| ID | Invariante |
| :--- | :--- |
| F5-I01 | O que a edição à mão aceita, o validador da geração também aceita. É a mesma função. |
| F5-I02 | A soma das horas de cada turma e módulo não muda ao mover. Ao remover, passa para "por colocar". Ao criar, sai de lá. |
| F5-I03 | Não se cria uma aula sem horas por dar nesse módulo. |
| F5-I04 | Uma falta em lote é tudo ou nada. |
| F5-I05 | Faltas, dívidas e créditos passados não mudam com uma edição. |
| F5-I06 | Uma edição à mão aumenta a revisão de planeamento. Uma proposta pendente fica velha. |
| F5-I07 | Duas pessoas a mexer na mesma aula: a segunda recebe `409` e vê o estado atual. |
| F5-I08 | A página pública não expõe nenhum nome nem identificador interno. |
| F5-I09 | Os módulos das aulas futuras recalculam-se depois de uma edição, como já acontece hoje. |

## States and Transitions

Aula publicada: `gerada` -> `movida` ou `removida`; ou `criada à mão`. O estado lê-se no histórico, não numa coluna. Desfazer volta ao estado anterior, com um registo novo.
Os estados de falta e de substituição não mudam. Ver o guia de faltas.

## Failure Modes

| Situação | Comportamento |
| :--- | :--- |
| Nenhum sítio possível | Diz a razão mais frequente e sugere registar a falta ou gerar de novo |
| O sítio ficou ocupado entretanto | `409`, com os sítios atualizados |
| Falta em dias sem aulas | "Não há aulas nesses dias." Nada se grava |
| Lote grande | Escolher as aulas por consulta e não por lista de identificadores. Já houve um erro de limite de parâmetros na aprovação em lote. |
| Link público desligado | A mesma resposta de hoje para um link desconhecido |

## Cenários de risco

| ID | Perigo | Cenário | Resultado exato |
| :--- | :--- | :--- | :--- |
| F5-R01 | Lote | Falta de 5 dias com 11 aulas, uma já com falta | 10 registos novos, 1 mantido, uma transação |
| F5-R02 | Lote parcial | O mesmo, com erro na oitava aula | Nenhum registo |
| F5-R03 | Conjunta | Falta do professor de uma aula conjunta | Um cartão, todas as turmas |
| F5-R04 | Mover | Mover para uma hora com a turma livre e o professor ocupado | Recusado, razão "professor ocupado" |
| F5-R05 | Mesmo juiz | 200 posições ao acaso de um horário real | A edição e `validate_candidate` concordam nas 200. No dia curto a edição pode ser mais exigente |
| F5-R06 | Viagem | Mover uma aula que deixa 20 minutos para mudar de edifício | Recusado, razão "viagem" |
| F5-R07 | Passado | Mover uma aula de ontem | Recusado |
| F5-R08 | Soma | Remover uma aula e gerar a atualização | A hora volta a ser colocada; total igual, exceto nos dois casos dos [riscos abertos](#passagem-para-a-fase-seguinte) |
| F5-R09 | Criar | Criar numa turma sem horas por dar na disciplina | Disciplina não aparece; pedido direto recusado |
| F5-R10 | Ordem dos módulos | Remover a primeira aula de M1 com M2 a seguir | As aulas seguintes passam a M1 até acabar; nenhum crédito passado muda |
| F5-R11 | Desfazer | Mover, desfazer | Mesma hora e sala; dois registos no histórico |
| F5-R12 | Corrida | Dois pedidos para a mesma sala e hora | Um grava, o outro recebe `409` |
| F5-R13 | Corrida com aprovação | Aprovar uma proposta durante uma edição | Uma das duas falha sem efeitos parciais |
| F5-R14 | Mesma disciplina | Professor B com M3 substitui A, que dava M1 | Aceite; crédito em M3 de B; dívida em M1 |
| F5-R15 | Cargo | Substituto com cargo protegido a essa hora | Excluído, com a razão |
| F5-R16 | Regra com datas | Substituto em férias | Excluído, com a razão |
| F5-R17 | Horas semanais | Substituto já no seu máximo | Excluído, com a razão |
| F5-R18 | Sala livre | Aula com falta decidida "por repor"; outra ainda por decidir | A primeira sala aparece livre, a segunda ocupada |
| F5-R19 | Privacidade | Ler toda a resposta pública | Sem nomes de pessoas, turmas ou disciplinas |
| F5-R20 | Isolamento | Link de uma escola com identificadores de outra | Nada de outra escola |
| F5-R21 | Contagem depois | Sumários desligados; uma semana com aulas movidas passa | Conta cada hora uma vez (F1-I03) |
| F5-R22 | Carga real | Calcular os sítios de uma aula com 36 turmas no ano | Menos de 2 segundos |

## Divisão proposta

Dividida em cinco grupos no [WBS](PHASE_5_DAILY_OPERATIONS_WBS.md#slices). O lote de faltas precisa primeiro de sugestões rápidas, por isso a primeira linha original passou a dois grupos.

| Grupo | Conteúdo | Decisões |
| :--- | :--- | :--- |
| 1 | Substituições | D19 a D23 |
| 2 | Falta de vários dias | D01 a D08 |
| 3 | `[MOTOR]` Sítios possíveis e edição à mão, no servidor. Começa por F5-R05 | D09 a D18 |
| 4 | Edição à mão, no ecrã, e a primeira aceitação com dados reais | D09 a D18 |
| 5 | Horário por sala, página pública de salas livres e fecho | D24 a D30 |

As jornadas de browser vivem em `frontend/e2e/operations/`, `scheduler/` e `public-timetable/`. `scripts/test-plan.mjs` já corre essas pastas.

## Coexistência

O período publicado (fase 6) ainda não existe. Nesta fase, "protegido" é a janela de estabilidade atual.
`week_schedule` devolve cerca de 30 campos que a grelha lê. Acrescentar sem mudar nomes.
A decisão D07 do horário público, uma falta com decisão mostra "Sem aula", mantém-se.

## Verification Procedure

Além da [aceitação comum](README.md#aceitação-de-cada-fase):

1. Com o ano da escola piloto publicado, registar uma falta de uma semana. Contar os cliques: no máximo 6 com as sugestões aceites.
2. Mover 10 aulas, criar 3 e remover 3. Correr o validador sobre o horário inteiro: zero violações novas.
3. Gerar a atualização. As horas removidas voltam a ter lugar, exceto nos dois casos dos [riscos abertos](#passagem-para-a-fase-seguinte).
4. Abrir a página pública num telemóvel, sem sessão.
5. Confirmar o ensaio 2 de HO-03: tentar criar, mover e gerar aulas numa turma em FCT.
6. O responsável faz os passos 1 e 2 sozinho, sem ajuda.

## Passagem para a fase seguinte

**Contratos entregues** (caminhos em `backend/app/`; PR #375–#377, #390, #399–#405):

- Substituições: `scheduler/domain/substitution.py` (`ordered_candidates`, `candidate_rank_key`, `pick_substitute_room`, `block_limit_exclusions`, `school_rule_exclusions`, `teacher_limit_exclusions`, `role_margin`); `scheduler/infrastructure/substitute_facts.py` (`load_school_facts`, `load_lesson_facts`) lê os factos uma vez para todos os candidatos.
- Falta de vários dias: `POST /api/v1/occurrences/absence-period/preview` e `POST /api/v1/occurrences/absence-period` em `api/v1/endpoints/occurrences.py`; `scheduler/infrastructure/absence_period.py` (`preview_absence_period`, `record_absence_period`, `decide_card`). A gravação é tudo ou nada e compara a impressão digital.
- Troca de dia: `scheduler/domain/day_swap.py` (`relocate_swapped_lessons`, `swap_gaps`). A troca coloca as aulas e escolhe as posições que deixam menos furos; os que ficam vão para as exceções (`SWAP_GAP`).
- Edição à mão: `scheduler/domain/manual_edit.py` (`HandEditor`); `scheduler/infrastructure/manual_edit.py` (`lesson_places`, `class_offers`, `move_lesson`, `create_lesson`, `remove_lesson`, `undo_edit`); `/api/v1/lesson-edits` (e `/places`, `/offers`, `/move`, `/create`, `/remove`, `/{edit_id}/undo`) em `api/v1/endpoints/lesson_edits.py`; migração `0027_manual_lesson_edits`; histórico em `scheduler_state_version_events` (`SCHEDULE_LESSON`).
- Dívidas: `map_claim_units` em `scheduler/domain/teaching_units.py` dá a cada dívida a unidade com espaço; a dívida de uma turma com aula conjunta e aula própria da mesma disciplina fica primeiro na própria e o resto na conjunta.
- Horário por sala e salas livres: `room_id` em `GET /schedule/week` (`api/v1/endpoints/schedule.py`, `scheduler/infrastructure/operations.py`); `scheduler/domain/free_rooms.py` (`free_intervals`, `closed_hours`); `services/free_rooms_service.py` (`day_free_rooms`); `GET /api/v1/public/free-rooms/{token}` em `api/v1/endpoints/free_rooms.py`; migração `0028_free_rooms_link`; página `/salas-livres/:token` em `frontend/src/App.jsx`.
- Leituras que um pedido longo faz uma só vez: `scheduler/infrastructure/steady_reads.py` (`steady_reads`, `@steady`). Abrem o bloco a falta de vários dias e as consultas da lista de faltas, da semana do horário e dos cargos do professor. Uma leitura que o bloco pode mudar não leva a marca.
- Aceitação local: `backend/scripts/school_acceptance.py --phase 5` (`school_acceptance_phase5.py`).

**Desvios:**

- Os ecrãs (S12, S13) foram para produção num pull request próprio, antes da aceitação (S14), que fecha com S18.
- O plano não previa a correção #401: uma turma com uma aula conjunta e uma aula própria da mesma disciplina não conseguia gerar depois de várias faltas do professor.
- O plano não previa a correção #405: com um ano real, registar uma semana de faltas demorava 15 a 19 s, uma sugestão podia tirar o almoço ao substituto num dia num só edifício, e uma geração podia pôr aulas num dia com falta do professor.
- O ensaio final encontrou mais um defeito, corrigido com o fecho: as substituições já marcadas não contavam para as horas que a disciplina do substituto ainda tinha. Ficavam todas no mesmo módulo, mesmo depois de ele acabar, e a geração planeava essas horas a mais.
- As migrações são `0027` e `0028`, porque `0026_scheduler_read_indexes` já existia.

**Riscos abertos:**

- Uma turma com aula conjunta e aula própria da mesma disciplina recebe as dívidas por idade, numa só passagem. Se as aulas perdidas tiverem durações diferentes, a app pode não ver uma arrumação que existe e recusar a geração com `DEBT_EXCEEDS_RECOVERY_CAPACITY`. Com aulas da mesma duração não acontece.
- `configure_school_year` toma os bloqueios por uma ordem mais antiga do que uma edição à mão, por isso os dois ao mesmo tempo podem acabar num impasse da base de dados, que cancela um deles.
- Um evento do calendário pertence ao ano em que a data de início da escola estava quando foi criado. Se a escola mudar essa data de um ano civil para outro, os eventos antigos deixam de contar, e o ecrã mostra-os fora do ano.
- Uma geração não acrescenta aulas dentro dos dias protegidos. Uma hora retirada à mão nesses dias a uma disciplina seguida pode por isso ficar por colocar, quando o único sítio legal é o que ela tinha. A direção pode repô-la à mão.
- Uma hora retirada à mão a um professor que já tem horas por colocar volta a competir com as outras horas dele. A geração seguinte pode dar o lugar a outra aula do mesmo professor.
- O ensaio retira aulas só fora destes dois casos e nunca uma aula conjunta, cuja remoção está provada nos testes da API. Em dois ensaios anteriores, uma de três horas retiradas ficou por colocar, uma vez por cada um destes motivos.
- Uma geração não conta as aulas substituídas de um dia futuro como aulas da turma. Se tirar desse dia as aulas que estavam entre elas, a turma pode ficar com dois furos. No ensaio aconteceu num dia, com uma aula conjunta de duas turmas. O motor não tem hoje onde contar essas horas; o limite é anterior a esta fase.
- No fim de uma disciplina, uma substituição pode usar as horas que as aulas já marcadas iam gastar. Desde 28 de dezembro de 2026, o ecrã da falta não sugere uma disciplina cujas últimas horas já estão ocupadas nos dias protegidos ou por aulas dadas sem sumário. Se mesmo assim acontecer, a geração avança, mantém as duas aulas e mostra a hora a mais nas exceções da proposta.
- O número escrito à mão num módulo é o total verdadeiro até esse momento. Se for igual ao que o ecrã já mostra, nada se grava: uma aula anterior sem sumário continua então a contar à parte.
- Entre uma falta e a geração seguinte, o horário publicado ainda tem as aulas perdidas, por isso o validador queixa-se delas se julgar só esse horário.

**Medições** (28 dez. 2026, aceitação local, dados reais, base descartável, as mesmas datas da fase 4):

O mesmo trabalho da fase 4 (`--phase 4`) com o código final desta fase:

| | Fase 4 | Código final da fase 5 |
| :--- | ---: | ---: |
| Horas colocadas, rondas 1 e 2 | 20 117 e 21 139 | 20 117 e 21 139 |
| Furos das 36 turmas no ano; dias com dois | 498 h; 0 | 498 h; 0 |
| Gerar, rondas 1 e 2 | 492 e 361 s | 491 e 363 s; repetido mais tarde, 566 e 428 s |
| Aprovar, rondas 1 e 2 | 6 e 31 s | 6 e 30 s; repetido mais tarde, 7 e 34 s |
| Memória máxima | 633 MiB | 638 MiB; repetido mais tarde, 631 MiB |

A primeira medição é anterior às últimas correções das substituições, que não tocam neste trabalho. A repetição usa o código final e deu um resultado idêntico. Todas as etapas demoraram mais na mesma proporção, com outro programa a ocupar um núcleo do computador.

O ensaio da fase 5 (`--phase 5`), com faltas, edições à mão e uma segunda geração por cima, no código final:

| O que se mediu | Resultado | Limite |
| :--- | ---: | ---: |
| Falta de uma semana, 31 aulas: ver e gravar, cada um | até 7,4 s | 8 s |
| Falta de uma semana, 10 aulas | até 2,4 s | 3 s |
| Sítios possíveis de uma aula | até 1,5 s | 2 s |
| Mover, criar ou remover uma aula | até 1,5 s | 3 s |

- Nas duas faltas, 32 aulas ficaram com substituto e 9 em furo. Nenhuma ficou por decidir.
- 10 aulas mudadas, 3 criadas e 3 removidas. As três horas removidas voltaram a ter lugar na geração seguinte.
- Violações das regras: 0 antes das edições, 0 depois e 0 na segunda geração. Conflitos de professor, turma ou sala, com as substituições incluídas: 0.
- Horas: 21 098 colocadas e 3 168 por colocar, 24 266 no total, certas turma a turma.
- Furos depois da segunda geração: 505 h e três dias de turma com dois. Um é de uma turma com aulas mudadas à mão no ensaio, e a app avisa. Os outros dois são a aula conjunta dos riscos abertos.
- Gerar: 693 e 413 s, com o computador ocupado. Memória máxima: 696 MiB. A segunda geração parte de um horário com faltas e edições, por isso não se compara com a da fase 4.

## Source Map

- `backend/app/scheduler/infrastructure/occurrences.py`, `absence_period.py`, `substitute_facts.py`, `manual_edit.py`, `operations.py`, `snapshot.py`
- `backend/app/scheduler/domain/candidate_validation.py`, `day_swap.py`, `manual_edit.py`, `substitution.py`, `teaching_units.py`, `free_rooms.py`
- `backend/app/api/v1/endpoints/occurrences.py`, `lesson_edits.py`, `free_rooms.py`, `schedule.py`
- `backend/app/services/scheduler_state_service.py`, `public_timetable_service.py`, `free_rooms_service.py`
- `backend/alembic/versions/0027_manual_lesson_edits.py`, `0028_free_rooms_link.py`
- `backend/scripts/school_acceptance.py`, `school_acceptance_phase5.py`
- `frontend/src/pages/Occurrences.jsx`, `Schedules.jsx`, `FreeRooms.jsx`, `frontend/src/components/WeekGrid.jsx`, `LessonLogModal.jsx`
- `frontend/src/components/schedules/LessonPlaces.jsx`, `CreateLessonModal.jsx`, `LessonHistory.jsx`, `RemoveLessonConfirm.jsx`
- `frontend/src/features/operations/data.js`, `features/scheduling/data.js`, `features/freeRooms/data.js`, `features/schoolConfig/FreeRoomsSection.jsx`

## Related Documents

- [WBS da fase 5](PHASE_5_DAILY_OPERATIONS_WBS.md)
- [Fase 4 — Regras do horário](PHASE_4_SCHEDULE_RULES.md)
- [Fase 6 — Entregar](PHASE_6_DELIVERY.md)
