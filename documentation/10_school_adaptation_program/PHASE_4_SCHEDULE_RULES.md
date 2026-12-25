# Fase 4 — Regras do horário

## Purpose

A escola escreve as suas regras e o horário cumpre-as. Umas valem todo o ano, outras têm datas e acabam sozinhas.
**Mudanças:** M14–M22. **Programa:** [README](README.md).

## Intended Reader

O orquestrador da fase 4. É a fase com mais regras e a que o professor da escola vai comparar.

## Prerequisites

- Fase 3 fechada. Confirmar C05, C06 e C07.
- Perguntas A02 e A03 do [programa](README.md#perguntas-em-aberto): decididas pelo responsável a 22 de dezembro de 2026 (F4-D38 e F4-D44).
- Ler antes: [tech spec do motor](../03_scheduler_engine/SCHEDULER_V1_TECH_SPEC_V2.md), [Schedule Priorities](../03_scheduler_engine/SCHEDULE_PRIORITIES_TECH_SPEC.md), [Class Home Room](../02_domain_model/CLASS_HOME_ROOM_TECH_SPEC.md).
- Skills: `cronos-scheduler`, `cronos-backend`, `cronos-domain`, `cronos-frontend`, `cronos-frontend-designer`.

### Leitura do handover

| Documento | Secção | Para |
| :--- | :--- | :--- |
| HO-01 | "Turmas e módulos", "Atividades especiais", "Salas e locais", "Gestão" | Todas as regras |
| HO-CFG | `regras_configuraveis` (77) | Regras reais, uma a uma |
| HO-CFG | `02_REGRAS_SALAS` (37), `07_PLNM`, `08_EXTERNOS`, `20_ALMOCO_TURMAS`, `BVM_modelo`, `04_DISCIPLINAS`, `salas` | Valores reais |
| HO-03 | REG-01 a REG-07, CAL-01/02/03; ensaios 2, 3 e 4 | Aceitação |

As 77 regras têm quase só códigos. O tipo e os campos dizem o que fazem. Ler a [correspondência](#correspondência-com-as-regras-da-escola-piloto) antes do ficheiro.

## What the System Does

Origem: **(G)** responsável, **(H)** handover, **(D)** dados, **(T)** proposta técnica.

### Regras das turmas, em `/config` (M14, M15, M16)

| ID | Decisão |
| :--- | :--- |
| F4-D01 | (G) Máximo de horas de uma turma: 7 por dia e 35 por semana. São valores da escola. |
| F4-D02 | (T) As escolas novas nascem com 7 e 35. As que já existem ficam sem limite até o ligarem (I02). |
| F4-D03 | (H) Dia curto: com aulas num só turno, a turma tem pelo menos 3 horas; com aulas nos dois turnos, pelo menos 2 em cada. |
| F4-D04 | (H) Num dia com uma aula de grupo de 2 horas (M22), a turma tem pelo menos 3 outras horas. |
| F4-D05 | (G) O dia curto é uma regra obrigatória quando está ligada. |
| F4-D06 | (T) Exceções automáticas: a turma tem menos horas por dar do que o mínimo, ou a regra e as datas só deixam um dia curto. Fica assinalado. Nunca se perde uma hora em silêncio. |
| F4-D07 | (H) Almoço das turmas em dois turnos, por exemplo 12:30–13:30 e 13:30–14:30. Cada turma tem um deles livre em cada dia com aulas de manhã e de tarde. |
| F4-D08 | (H) Uma hora de almoço é o preferido, duas são aceites, três são proibidas. Os dois turnos usam-se de forma equilibrada. |
| F4-D09 | (H) Os turnos de almoço são de cada edifício. Um edifício sem turnos definidos usa a janela única de hoje. |

### Como se juntam as aulas (M17, M18)

| ID | Decisão |
| :--- | :--- |
| F4-D10 | (H) Cada disciplina pode ter uma **forma de bloco**: mínimo e máximo de horas seguidas, máximo por dia, um só turno. |
| F4-D11 | (H) Valor recomendado para as disciplinas tecnológicas: 2 a 4 seguidas, até 4 por dia, um só turno, o mesmo professor. |
| F4-D12 | (D) A escola marca as disciplinas tecnológicas. No ficheiro de abreviaturas a componente vem vazia; a lista está em `04_DISCIPLINAS`. |
| F4-D13 | (T) O mínimo do bloco cede quando já só falta uma hora do módulo ou quando não há outra forma de a dar. O máximo nunca cede. |
| F4-D14 | (H) Uma disciplina pode ser **concentrada**: acaba-se numa turma antes de começar na seguinte, com o mesmo professor. |
| F4-D15 | (H) Nas outras disciplinas, as aulas do mesmo dia ficam seguidas e no mesmo turno. É uma preferência, com o seu nível em "Prioridades do horário". |
| F4-D16 | (D) "Uma disciplina por dia" lê-se assim: cada disciplina num só bloco por dia. Já acontece em 95% das aulas dadas. É uma hipótese: ver F4-D44. |

### Regras com datas (M19, M20)

| ID | Decisão |
| :--- | :--- |
| F4-D17 | (G) Um só ecrã, **Regras**, com todas as regras da escola. Cada uma lê-se como uma frase. |
| F4-D18 | (H) Cada regra tem: tipo, a quem se aplica, quando, força (obrigatória ou preferência), estado e quem a criou. |
| F4-D19 | (H) Quando: sempre, entre duas datas, em dias da semana, em datas certas, ou de 15 em 15 dias com data de início própria. |
| F4-D20 | (H) Uma regra acabada sai sozinha do ativo e fica no histórico. |
| F4-D21 | (H) Estado: ativa, desligada ou por confirmar. Uma regra por confirmar não se aplica e aparece num aviso. |
| F4-D22 | (H) Duas regras obrigatórias que não se conseguem cumprir juntas aparecem antes de gerar, com as duas frases. A direção escolhe. |
| F4-D23 | (T) Ao criar, o ecrã pede só os campos do tipo escolhido. Mostra quantas aulas publicadas a regra afeta. |
| F4-D24 | (H) Pode copiar-se uma regra, por exemplo para outro período. |
| F4-D25 | (G) Férias ou ausência longa conhecida: uma regra "Não disponível" com datas. O horário refaz-se à volta. Não é uma falta. |
| F4-D26 | (H) Uma semana incompleta usa valores proporcionais aos dias de aulas, nas regras de horas por semana que o permitam. |

### Salas (M21)

| ID | Decisão |
| :--- | :--- |
| F4-D27 | (H) Cada sala tem número de computadores e cursos preferidos. (D) Os dados não trazem televisões: não as criar. |
| F4-D28 | (H) Uma disciplina pode exigir computadores. |
| F4-D29 | (H) Regras de sala: obrigatória, preferida, reservada, interdita. Aplicam-se a professor, disciplina, turma ou curso, com exceções por turma. |
| F4-D30 | (H) **Obrigatória:** a aula só pode ser numa dessas salas. Outros podem usá-las quando livres. |
| F4-D31 | (H) **Reservada:** ninguém mais a usa, nem quando está livre. |
| F4-D32 | (H) Ordem de escolha: salas obrigatórias; sala da turma; salas do curso; qualquer sala livre que sirva. |
| F4-D33 | (H) Em aulas seguidas da mesma turma, manter a mesma sala. O Cronos já o faz. |
| F4-D34 | (T) Estas regras usam o mesmo ecrã e a mesma tabela das outras. |

### Grupos e atividades fora da escola (M22)

| ID | Decisão |
| :--- | :--- |
| F4-D35 | (G) Um **grupo** junta alguns alunos de várias turmas, com um professor, uma sala e horas por semana. Só se escreve o número de alunos, nunca nomes (G03). |
| F4-D36 | (G) Um grupo pode estar **ligado a uma disciplina**: as turmas do grupo têm essa disciplina à mesma hora, e os alunos do grupo saem para a sua aula. |
| F4-D37 | (H) Uma turma do grupo pode ficar fora da ligação. Então a aula do grupo é numa hora em que a turma não tem aulas, ou bloqueia a turma inteira. |
| F4-D38 | (G) O Cronos recusa um grupo impossível, diz porquê e mostra as saídas: tirar uma turma da ligação ou criar outro grupo. A direção escolhe. Exemplo real: duas turmas ligadas têm o mesmo professor na disciplina e não têm aula juntas. |
| F4-D39 | (H) Uma **atividade fora da escola** tem turma, local, dia da semana, horas, professores e disciplina. Ocupa essas horas e liberta a sala. |
| F4-D40 | (H) Os módulos dados na atividade seguem o plano da turma. |
| F4-D41 | (H) Pode limitar-se o número de professores da mesma disciplina a dar aulas ao mesmo tempo. A escola piloto usa 2 em Educação Física. |
| F4-D42 | (H) Uma disciplina pode só poder acontecer em certas horas de um edifício. |

### Decisões de 22 de dezembro de 2026

| ID | Decisão |
| :--- | :--- |
| F4-D43 | (G) Uma regra com datas pode mudar a margem dos cargos de um professor, por exemplo 100% em vez de 50%. Os cargos protegidos nunca cedem. |
| F4-D44 | (G) A regra "uma disciplina por dia" (F4-D16) espera pela resposta do professor da escola. Fica fora da fase. F4-D15 mantém-se. |

### Fora do âmbito

Regras escritas em texto livre. Comparar arranques pela semana A ou B. Os botões de melhoria (G10).

## Why the Behavior Exists

A escola piloto usa 77 regras. Só 22 são permanentes; 49 valem apenas duas semanas. Sem datas, a direção teria de as ligar e desligar à mão.

## Components and Ownership

### Correspondência com as regras da escola piloto

| Tipo no ficheiro | N.º | No Cronos |
| :--- | :--- | :--- |
| `bloqueio` | 16 | Regra "Não disponível": professor, turma ou professor num edifício |
| `troca_disponibilidade` | 1 | Regra "Trocar um dia": o professor vem num dia em vez de outro |
| `dias_letivos` | 2 | Regra "Dias com aulas por semana", máximo |
| `carga` | 6 | Regra "Horas por semana de um professor": exatas, máximo, mínimo ou intervalo |
| `equilibrio` | 2 | Regra "Repartir entre turmas": diferença máxima |
| `prioridade` | 3 | Regra "Dar prioridade a turmas" de um professor |
| `disciplina` | 8 | Regra "Horas de uma disciplina ou módulo". Todas têm zero horas: não dar esse módulo nesse período. |
| `janela` | 5 | Regra "Aula em hora marcada" |
| `concentracao`, `continuidade` | 4 | F4-D14, por disciplina |
| `tecnologia`, `turno` (tecnológica) | 3 | F4-D10 e F4-D11, com exceções por data |
| `turno` (todas), `turma_seguida` | 2 | F4-D15, prioridade |
| `uma_disciplina_dia` | 1 | Fora da fase (F4-D44) |
| `flexibilidade` | 8 | Exceção com datas: aceitar blocos de 2 ou outra sala, para um professor |
| `desporto` | 2 | F4-D42 e F4-D39 |
| `simultaneidade` | 1 | F4-D41 |
| `sala_obrigatoria` e `02_REGRAS_SALAS` | 2 + 37 | F4-D29 |
| `cargo` com datas | 7 | F4-D43: regra "Margem dos cargos de um professor" |
| `cargo` geral, `reuniao` | 4 | Fase 3 |

Se uma regra real não couber em nenhum tipo, parar e mostrar ao responsável. Não criar um tipo só para ela.

### Primitivas do motor

Uma regra traduz-se no snapshot para poucas primitivas. O motor não conhece tipos de regra da escola.

| Primitiva | Existe hoje | Serve |
| :--- | :--- | :--- |
| Intervalo proibido ou desfavorável de um recurso | Sim (`Unavailability`) | Não disponível, trocar um dia, módulo sem aulas num período |
| Máximo e mínimo de minutos de um recurso por dia ou semana | Não | Horas da turma, horas do professor, dias com aulas |
| Forma do dia de uma turma | Parcial (`class_day_gaps.py`) | Dias curtos, turnos de almoço |
| Forma de bloco de uma atribuição | Não | Tecnologia, concentração |
| Salas por atribuição e data | Fase 3 (C07) | Regras de salas |
| Aula em posição fixa | Parcial (aulas protegidas) | Hora marcada, atividade fora |
| Atribuições à mesma hora | Parcial (aulas conjuntas) | Grupo ligado a disciplina |
| Contagem máxima em simultâneo | Não | Professores da mesma disciplina |

### Inventário

Medido em `44a6ba21`.

| Área | Ficheiros |
| :--- | :--- |
| Regras atuais, sem ecrã | `models.py` (`Constraint`), `domain/constraint_policy.py` (cobertura obrigatória de 100%), `services/schedule_service.py`, `endpoints/schedule.py` (`/constraints/`) |
| Leitores de `Constraint` | `infrastructure/snapshot.py`, `services/grid_change_service.py`, `preflight_service.py`, `resource_removal.py`, `scheduler_fingerprint_service.py`, `timeslot_service.py` |
| Validador | `domain/candidate_validation.py` (`lesson_violations`, `validate_candidate`, `_check_lunch`) |
| Construção | `infrastructure/constructive.py`, `construction_support.py`, `recovery_construction.py`, `class_day_compaction.py`, `room_assignment.py` |
| Pesquisa exata | `infrastructure/placement_model.py`, `annual_model.py` |
| Almoço | `domain/candidate.py` (`LunchRule`), `teacher_presence.py`, `quality.py`, `priority_value.py`, `priority_metrics.py`, `class_day_gaps.py` |
| Prioridades | `domain/priorities.py`, `priority_value.py`, `priority_metrics.py`, `frontend/src/features/schoolConfig/schedulePriorities.js` |
| Salas | `domain/constraint_policy.py` (`assess_room_eligibility`), `home_rooms.py`, `infrastructure/room_assignment.py`, `services/room_service.py`, `pages/Rooms.jsx`, `components/Forms/RoomForm.jsx` |
| Diagnóstico | `domain/diagnostics.py`, `services/preflight_service.py`, `infrastructure/queries.py` |

### Substituir o mecanismo antigo

(T) A tabela `constraint` e a sua API não têm ecrã. A tabela nova de regras substitui-as. A migração passa as linhas que existirem. No fim da fase não ficam dois mecanismos.

## Data or Request Flow

1. A direção cria a regra numa frase: quem, o quê, quando.
2. O Cronos verifica conflitos e mostra o efeito nas aulas publicadas.
3. Guardar regista a mudança e torna velha a proposta pendente.
4. Na geração, o snapshot traduz as regras em vigor em cada data para primitivas.
5. O validador confirma cada regra obrigatória. As preferências medem-se e mostram-se.

## Contracts and Invariants

| ID | Invariante |
| :--- | :--- |
| F4-I01 | Uma regra obrigatória em vigor nunca é violada por uma aula nova. Se não couber, a hora fica por colocar, com o nome da regra como causa. |
| F4-I02 | Uma regra só tem efeito nas datas em que está em vigor. |
| F4-I03 | Uma regra nova não muda sozinha aulas já publicadas e protegidas. Mostra o conflito. |
| F4-I04 | `lesson_violations` devolve todas as violações que dependem só da aula e da sua data. As que dependem do dia ou da semana têm uma função própria, também pura, para a fase 5 reutilizar (C09). |
| F4-I05 | As regras fazem parte do digest do snapshot e do fingerprint. |
| F4-I06 | Sem nenhuma regra e sem limites, o horário é igual ao de antes da fase. |
| F4-I07 | O histórico nunca se revalida com regras novas. |

## States and Transitions

Regra: `por confirmar` -> `ativa` <-> `desligada`. Fora das datas, uma regra ativa mostra-se como "ainda não começou" ou "terminou". Isso calcula-se, não se grava.

## Failure Modes

| Situação | Comportamento |
| :--- | :--- |
| Duas regras obrigatórias contraditórias | Lista antes de gerar; a geração pode seguir e deixa horas por colocar |
| Regra sobre alguém arquivado | Aviso; não se aplica |
| Sala obrigatória ocupada ou pequena | Horas por colocar com a causa "sala" e o nome da sala |
| Grupo impossível | Recusado ao guardar, com as turmas e o professor em causa |
| Regra por confirmar | Aviso permanente no ecrã Regras, nunca aplicada |

## Cenários de risco

| ID | Perigo | Cenário | Resultado exato |
| :--- | :--- | :--- | :--- |
| F4-R01 | Limite semanal | Turma com 40 horas livres e limite de 35 | No máximo 2 100 minutos em cada semana |
| F4-R02 | Limite diário | Limite de 7, 8 tempos na grelha | No máximo 7 por dia |
| F4-R03 | Dia curto | Turma com 1 hora possível à sexta | Nenhuma aula à sexta, se as horas couberem noutro dia |
| F4-R04 | Dia curto inevitável | Última semana, 2 horas por dar | Ficam num dia, assinaladas como exceção |
| F4-R05 | Dois turnos | 4 horas de manhã e 1 à tarde | Recusado; 4 e 2, ou só a manhã |
| F4-R06 | Almoço | Aulas até às 12:25 e depois das 15:45 | Recusado: mais de 2 horas de almoço |
| F4-R07 | Equilíbrio | 20 turmas com aulas de manhã e de tarde | Diferença entre os dois turnos menor do que sem a regra; valor registado |
| F4-R08 | Bloco | Disciplina tecnológica com 5 horas por dar | 3 + 2, ou 2 + 3; nunca 4 + 1 nem 5 seguidas |
| F4-R09 | Módulo ímpar | Módulo com 1 hora por dar | Dada sozinha, sem erro |
| F4-R10 | Datas | "Não disponível" de 10 dias a meio do ano | Zero aulas nesses 10 dias; as horas aparecem noutras datas |
| F4-R11 | Fim da regra | A mesma, um dia depois do fim | O professor volta a ter aulas nesse dia |
| F4-R12 | Sobreposição | Duas regras iguais com datas que se cruzam | Efeito uma só vez |
| F4-R13 | Horas exatas | Professor com exatamente 12 por semana, semana com 4 dias | Valor proporcional, mostrado antes de gerar |
| F4-R14 | Zero horas | "Zero horas do módulo M até 15 de dezembro" | M começa depois; os módulos seguintes do mesmo professor esperam |
| F4-R15 | Reservada | Sala reservada ao professor A, livre à segunda | O professor B nunca a usa |
| F4-R16 | Obrigatória | Sala obrigatória de A, livre à segunda | B pode usá-la |
| F4-R17 | Exceção | Sala obrigatória do professor, exceto numa turma | Essa turma usa as outras |
| F4-R18 | Lotação conjunta | Sala obrigatória com menos lugares do que as duas turmas | Causa "sala pequena", nunca aula sem lugares |
| F4-R19 | Grupo ligado | 4 turmas com a disciplina ligada, 4 professores diferentes | A disciplina à mesma hora nas 4, 2 vezes por semana, com a aula do grupo noutra sala |
| F4-R20 | Grupo impossível | O mesmo, com um professor em 2 das turmas, sem aula conjunta | Recusado ao guardar, com o nome do professor |
| F4-R21 | Grupo e conjunta | 2 das turmas têm a disciplina em conjunto | Aceite; contam como uma aula |
| F4-R22 | Fora da escola | Dia inteiro fora, com 7 horas | 7 horas nesse dia, sala libertada, professor com viagem respeitada |
| F4-R23 | Simultâneas | 3 professores da disciplina, limite de 2 | Nunca 3 ao mesmo tempo, em todos os edifícios |
| F4-R24 | Edição antiga | Regra criada com aulas publicadas contra ela | As aulas protegidas ficam; o conflito aparece |
| F4-R25 | Concentração | Professor com 3 turmas na disciplina concentrada | A segunda turma só começa depois de a primeira acabar |
| F4-R26 | Digest | Criar e desligar uma regra | O digest volta ao valor inicial |
| F4-R27 | Isolamento | Regra com professor de outra escola | `404`, sem fuga |
| F4-R28 | Carga real | Todas as regras reais ativas, 36 turmas | Termina no tempo e memória atuais; horas por colocar registadas |

## Divisão proposta

| PR | Conteúdo | Notas |
| :--- | :--- | :--- |
| 1 | Tabela, ecrã Regras e os tipos que usam `Unavailability` (D17–D25) | Entrega logo férias e bloqueios. Substitui `constraint`. |
| 2 | `[MOTOR]` Limites, dias curtos, almoço e horas do professor (D01–D09, D26, M19) | Primeiro o validador; depois cada construtor |
| 3 | `[MOTOR]` Blocos, concentração e agrupamento (D10–D16) | Depende do PR 2 |
| 4 | Salas (D27–D34) | `[MOTOR]` em `room_assignment.py`. Pode correr em paralelo com o PR 3. |
| 5 | `[MOTOR]` Grupos, atividades fora e simultâneos (D35–D42) | O mais específico. Último. |

Esta fase tem 5 pull requests. Se uma preferência não ajudar com dados reais, deixar a medição e tirar a regra do motor.

## Coexistência

As prioridades do horário têm 11 critérios e pesos calibrados. Um critério novo exige repetir a medição do [registo de engenharia](../03_scheduler_engine/SCHEDULE_PRIORITIES_ENGINEERING_LOG.md).
A decisão "1 furo por dia de turma é tolerado, 2 são proibidos" mantém-se. O handover pede 0 furos quando possível, o que já é a preferência atual.

## Verification Procedure

Além da [aceitação comum](README.md#aceitação-de-cada-fase):

1. Criar no Cronos as regras da escola piloto com um script fora do repositório: 71 ativas, 6 desligadas, e as 37 de salas, com 10 por confirmar.
2. Confirmar que cada regra real cabe num tipo da [correspondência](#correspondência-com-as-regras-da-escola-piloto).
3. Gerar o ano. Um verificador independente, escrito a partir do handover e não do código, conta as violações de cada regra obrigatória. O resultado é zero.
4. Listar as horas por colocar por causa. Mostrar ao responsável as 5 maiores.
5. Gerar com e sem cada preferência nova e registar o efeito em horas por semana.
6. Confirmar os ensaios 2, 3 e 4 de HO-03, sem a comparação A/B.
7. Mostrar o horário ao responsável. É o primeiro que o professor pode comparar com o dele.

## Passagem para a fase seguinte

**Contratos entregues** (caminhos em `backend/app/`; PR #337–#366):

- Regras: `school_rule` e `school_rule_target` (migração `0020_school_rules`); tipos, força, estado e vigência em `scheduler/domain/school_rules.py` (`validate_rule`, `in_force_on`, `effective_status`, `rule_conflicts`, `rule_sentence`); `services/school_rule_service.py`; `/api/v1/school-rules` (e `/preview`, `/{rule_id}/status`).
- Primitivas: `SchoolRuleSet` em `scheduler/domain/rule_primitives.py`. `scheduler/infrastructure/rule_translation.py` traduz as regras; o motor não conhece os tipos.
- C09, funções puras de `scheduler/domain/candidate_validation.py`: `lesson_violations` (uma aula), `day_violations` e `week_violations` (turma), `teacher_week_violations`, `block_violations`, `simultaneous_limit_violations`. `day_rule_breaches` conta o que um dia já quebra: uma mudança à mão aceita-se quando a conta não sobe. É assim que `day_swap.py` decide.
- Salas: `RoomChoice` e `scheduler/domain/room_eligibility.py`.
- Horas das turmas e turnos de almoço: `0021_class_hour_rules`, `scheduler/domain/class_day_shape.py`. Blocos e equipamento: `0022_subject_blocks_room_equipment`, `scheduler/domain/block_shape.py`.
- Grupos: `student_group`, `student_group_class`, `scheduler_group_lesson_v1` (`0023_student_groups`); `services/student_group_service.py`; `/api/v1/student-groups`; `scheduler/domain/group_slots.py` (`plan_groups`).
- Exceções explicadas: `rule_shortfalls` e `schedule_exceptions` em `scheduler/domain/rule_shortfalls.py`.
- A tabela `constraint` acabou (`0024_convert_constraints`, `0025_drop_constraint`).
- Aceitação local: `backend/scripts/school_acceptance.py --phase 4` (`school_acceptance_phase4.py`, verificador escrito a partir do ficheiro da escola).

**Desvios:**

- Ao mudar a grelha já não se pergunta por "copiar ou descartar" regras: uma regra guarda horas.
- Uma janela de disciplina aceita dias da semana e um intervalo de datas, sem datas soltas nem quinzenas.
- As regras de sala indicam salas, não um edifício.

**Riscos abertos:**

- As horas do grupo não contam para o máximo diário da turma, por isso o gerador não impede que um aluno do grupo passe das 7 horas. No ano medido não aconteceu em nenhum dia.
- Um grupo sem data de fim continua até ao fim do ano, também em dias sem outras aulas da turma.
- Uma turma com parte da disciplina concentrada em aula conjunta tem duas unidades: uma pode começar muito antes da outra (7 casos).
- Uma troca de dia pode abrir um furo num dia publicado. Fica para a substituição (fase 5).
- Mudar só o professor de um grupo não aparece na comparação da proposta. O efeito de uma reunião não mostra aulas de grupo.
- As horas já dadas na semana em curso não contam para a margem dos cargos.

**Medições** (aceitação local, dados reais, base descartável, início 4 jan., data preferencial 2 jul., limite 30 jul., com três grupos):

- Ronda 1: `PARTIAL` em 492 s. 20 117 de 24 266 horas de turma colocadas (83%). Aprovar: 6 s.
- Ronda 2, com as 36 turmas autorizadas: `PARTIAL` em 361 s. 21 139 horas (87%; 21 678 na fase 3, sem regras). Aprovar: 31 s.
- Por colocar, por causa (uma aula conjunta conta uma vez): módulos sem professor ativo 1 733 h, falta de tempo do professor 610 h, falta de horas em comum 410 h, máximo de horas da turma 113 h, forma dos blocos 25 h.
- Regras: 99 criadas a partir do ficheiro da escola, 3 recusadas (duas de professores que já saíram da escola e uma de uma sala fora de uso). Zero violações nas duas rondas, também em `F3-I01` a `F3-I06`. Uma aula em hora marcada pediu 2 horas num dia e não as teve.
- Furos das 36 turmas: 498 h no ano e nenhum dia com dois. Com a hora do grupo contada como ocupada, os alunos de um dos grupos têm 4 dias com dois furos.
- Memória máxima do processo: 633 MiB (523 MiB na fase 3).

## Source Map

- `backend/app/scheduler/domain/candidate_validation.py`, `room_eligibility.py`, `school_rules.py`, `rule_primitives.py`, `priorities.py`
- `backend/app/scheduler/infrastructure/rule_translation.py`, `snapshot.py`, `constructive.py`, `room_assignment.py`
- `backend/app/services/school_rule_service.py`, `student_group_service.py`; `frontend/src/features/schoolRules/`
- `frontend/src/features/schoolConfig/`

## Related Documents

- [Fase 3 — Edifícios, disponibilidade e cargos](PHASE_3_BUILDINGS_AVAILABILITY_ROLES.md)
- [Fase 5 — Dia a dia da direção](PHASE_5_DAILY_OPERATIONS.md)
- [WBS da fase 4](PHASE_4_SCHEDULE_RULES_WBS.md)
