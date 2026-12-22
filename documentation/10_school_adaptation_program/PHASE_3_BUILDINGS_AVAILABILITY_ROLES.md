# Fase 3 — Edifícios, disponibilidade e cargos

## Purpose

O Cronos passa a conhecer os edifícios da escola, o tempo para ir de um ao outro, quando e onde cada professor pode dar aulas, e os cargos que lhe ocupam tempo.
**Mudanças:** M08–M13. **Programa:** [README](README.md).

## Intended Reader

O orquestrador da fase 3.

## Prerequisites

- Fase 2 fechada. Confirmar C05: o motor aceita horas por colocar.
- Ler antes: [School Configuration](../02_domain_model/SCHOOL_CONFIGURATION.md), [Teacher Availability Import](../02_domain_model/TEACHER_AVAILABILITY_IMPORT_TECH_SPEC.md), [Class Availability](../02_domain_model/CLASS_AVAILABILITY_TECH_SPEC.md), [Teacher Presence](../02_domain_model/TEACHER_PRESENCE_TECH_SPEC.md), [Class Home Room](../02_domain_model/CLASS_HOME_ROOM_TECH_SPEC.md).
- Skills: `cronos-scheduler`, `cronos-backend`, `cronos-domain`, `cronos-frontend`, `cronos-frontend-designer`.

### Leitura do handover

| Documento | Secção | Para |
| :--- | :--- | :--- |
| HO-01 | "Calendário, disponibilidades e regras", os dois primeiros parágrafos | Disponibilidade, deslocações, semanas alternadas |
| HO-01 | "Cargos e reuniões" | Conversão, proteção e margem |
| HO-02 | "Disponibilidades" | Formato do ficheiro |
| HO-CFG | `09_GRELHAS`, `10_DESLOCACOES`, `03_TURMAS`, regras `cargo`, `reuniao` e `troca_disponibilidade` | Valores reais |
| HO-DSD | Folha DSD, colunas I, L e N | Horas anuais de cargos |
| HO-03 | CAL-01/02/03, REG-01/02/03 | Aceitação |

## What the System Does

Origem: **(G)** responsável, **(H)** handover, **(D)** dados, **(T)** proposta técnica.

### Edifícios (M08)

| ID | Decisão |
| :--- | :--- |
| F3-D01 | (G) A escola cria os edifícios que quiser. Um edifício é a Sede ou o polo inteiro. |
| F3-D02 | (T) Cada escola tem pelo menos um edifício. A migração cria o primeiro e liga-lhe as turmas, salas e grelhas atuais. |
| F3-D03 | (G) Cada edifício tem a sua grelha horária e as suas salas. Cada turma tem um edifício. |
| F3-D04 | (T) Com um só edifício, a palavra não aparece em ecrã nenhum, exceto no botão para criar outro. |
| F3-D05 | (T) Um local exterior, por exemplo uma piscina, é um edifício sem grelha própria. Usa a grelha do edifício da turma. |
| F3-D06 | (H) As horas dos edifícios podem não coincidir. Os choques medem-se em minutos reais, nunca pelo número do tempo. |
| F3-D07 | (T) Um edifício com turmas, salas ou aulas futuras não se apaga. Segue as regras de [Resource Removal](../05_backend_api/RESOURCE_REMOVAL.md). |

### Turmas que mudam de edifício (M09)

| ID | Decisão |
| :--- | :--- |
| F3-D08 | (H) Uma turma pode passar certos dias da semana noutro edifício, com datas de início e de fim. |
| F3-D09 | (T) A mudança é do dia inteiro. A grelha e as salas desse dia são as do edifício onde a turma está. |
| F3-D10 | (T) As salas possíveis de uma aula passam a depender da data (C07). |
| F3-D11 | (T) Uma aula conjunta só existe num dia em que as turmas estão no mesmo edifício. |

### Deslocações (M10)

| ID | Decisão |
| :--- | :--- |
| F3-D12 | (H) Um professor troca de edifício no máximo uma vez por dia. |
| F3-D13 | (H) Entre o fim de uma aula num edifício e o início da seguinte noutro há pelo menos 30 minutos. O valor é da escola, um para todos os pares. |
| F3-D14 | (H) A viagem não gasta a hora de almoço. No dia de viagem, o professor tem a viagem e o almoço completo. |
| F3-D15 | (T) É uma regra obrigatória. Vale nos quatro caminhos (I01). |
| F3-D16 | (T) Uma turma nunca troca de edifício a meio do dia. |

### Disponibilidade (M11)

| ID | Decisão |
| :--- | :--- |
| F3-D17 | (G) As marcas da escola substituem os quatro níveis: **Aulas** (horas preferidas), **Adicionais** (só se for preciso), **Cargos**, e em branco (não pode). |
| F3-D18 | (H) Quem não entregou nada está disponível a qualquer hora. |
| F3-D19 | (D) A marca diz também em que edifício. Cada edifício tem a sua grelha de disponibilidade. Na escola piloto, 7 professores marcaram os dois. |
| F3-D20 | (H) O professor pode indicar a que horas almoça, por dia. Sem indicação, vale a regra da escola. |
| F3-D21 | (T) "Dia completo" é um botão que marca o dia inteiro. Não é uma marca nova. |
| F3-D22 | (T) Conversão dos dados atuais, sem mudar o efeito. Professor com algum Preferencial: Preferencial passa a Aulas, Neutro e Evitar a Adicionais. Professor sem Preferencial: Neutro passa a Aulas, Evitar a Adicionais. Impossível passa a em branco. Hoje uma célula sem registo vale Neutro: a migração escreve-lhe a marca. Um professor sem nenhum registo fica "sem proposta". |
| F3-D23 | (T) A disponibilidade das turmas mantém-se, é opcional e usa as mesmas marcas, sem Cargos. Uma turma sem grelha está sempre disponível. |
| F3-D24 | (T) O CSV de disponibilidade passa a usar as marcas novas. Os nomes antigos dão erro com a correspondência. |
| F3-D25 | (H) O Cronos lê também o ficheiro de propostas da escola (HO-DISP): a última proposta válida de cada professor. |
| F3-D26 | (H) Antes de gerar, o Cronos avisa dos professores sem proposta e dos que têm menos horas marcadas do que aulas para dar. |

### De 15 em 15 dias (M12)

| ID | Decisão |
| :--- | :--- |
| F3-D27 | (G) Um professor pode ter duas grelhas de disponibilidade, semana 1 e semana 2, que alternam. |
| F3-D28 | (H) A alternância tem uma data de início própria. Gerar, publicar ou exportar um período não a muda. |
| F3-D29 | (T) As semanas contam-se de segunda a segunda, incluindo as de férias. A contagem nunca pára. |
| F3-D30 | (T) A opção está na grelha do professor: "Alterna de 15 em 15 dias". Desligada, não se vê. |

### Cargos e reuniões (M13)

| ID | Decisão |
| :--- | :--- |
| F3-D31 | (H) Cada professor pode ter horas anuais de cargos. Os tipos são da escola; nascem com Direção de turma, Direção de curso, Direção e Outros. |
| F3-D32 | (H) Horas por semana = horas por ano ÷ 40. O 40 é da escola. Exemplo: 80 por ano são 2 por semana. |
| F3-D33 | (H) As aulas têm prioridade. Um cargo pode ceder horas às aulas até uma margem da escola, 50% por omissão. Um cargo protegido nunca cede. |
| F3-D34 | (T) Um cargo protegido tem dias e horas fixos. Para o motor, é tempo em que o professor não pode dar aulas. |
| F3-D35 | (T) Um cargo não protegido reserva horas livres na semana. As aulas colocam-se primeiro; depois o cargo ocupa as células Cargos que sobrarem, e a seguir as outras livres. |
| F3-D36 | (H) Uma reunião tem data, hora e participantes: um grupo, todos, ou todos menos alguns. Ocupa os professores e conta para o cargo, sem contar duas vezes. |
| F3-D37 | (H) As horas de cargo nunca contam como aulas, nem no ritmo nem na carga. |
| F3-D38 | (G) A escola indica o diretor de cada turma e de cada curso. Serve as reuniões e os PDF. |
| F3-D39 | (D) A DSD traz só as horas de cargo. Não diz de que turma ou curso. Isso escreve-se no Cronos, na página da turma e do curso. |
| F3-D40 | (T) A importação da DSD passa a ler as colunas de cargos. |

### Fora do âmbito

Janelas fixas das atividades exteriores e grupos de alunos: fase 4. Almoço das turmas em dois turnos: fase 4. Bloqueios e férias com datas: fase 4.

## Why the Behavior Exists

A escola piloto tem dois edifícios com horas diferentes: um começa às 09:00, o outro às 08:30. Com uma só grelha, o Cronos não consegue marcar as duas.
Sete professores trabalham nos dois. Sem tempo de viagem, o horário seria impossível de cumprir.

## Components and Ownership

### Inventário

Medido em `44a6ba21`.

| Área | Ficheiros | O que muda |
| :--- | :--- | :--- |
| Grelha | `domain/grid_versions.py`, `timetable.py`; `services/grid_version_service.py`, `grid_change_service.py`, `timeslot_service.py`, `settings_service.py`, `foundation_service.py`; `endpoints/timeslots.py`, `org_settings.py` | Uma grelha por edifício |
| Leitores de blocos | `infrastructure/snapshot.py` (`_resolve_grid_blocks`, `_reject_overlapping_slots`, `_load_calendar`), `jobs.py`, `proposals.py`, `occurrences.py`, `operations.py`; `services/availability_matrix_service.py`, `class_availability_service.py`, `teacher_service.py`, `internship_flow_service.py`, `preflight_service.py`, `scheduler_fingerprint_service.py`, `schedule_service.py`, `school_readiness_service.py`, `school_year_reset_service.py`, `bulk_import_service.py` | Escolher o edifício certo |
| Períodos e elegibilidade | `domain/candidate.py` (`GridSlot`, `Assignment.eligible_room_ids`), `capacity.py` (`eligible_periods`, `available_rooms`, `room_free`), `calendar.py` | Edifício por data; salas por data |
| Regra de viagem | `domain/candidate_validation.py`, `infrastructure/constructive.py`, `recovery_construction.py`, `placement_model.py`, `class_day_compaction.py`, `room_assignment.py` | Nova regra obrigatória |
| Almoço e presença | `domain/teacher_presence.py`, `candidate.py` (`LunchRule`), `snapshot.py` (`_load_lunch_rule`) | Almoço por edifício e por professor |
| Marcas | `models.py` (`PreferenceLevel`, `Availability`, `ClassAvailability`), `schemas.py`, `snapshot.py` (`_preference_unavailability`), `domain/availability_priority.py`, `infrastructure/occurrences.py`, `services/member_service.py`, `bulk_import_policy.py` | Novos nomes e nova omissão |
| Interface das marcas | `frontend/src/constants.js`, `components/AvailabilityGrid.jsx`, `AvailabilityEditorModal.jsx`, `AvailabilityToolbar.jsx`, `TeacherAvailabilityModal.jsx`, `ClassAvailabilityModal.jsx`, `pages/MyAvailability.jsx`, `AnalyticsHeatmap.jsx`, `features/schoolConfig/schedulePriorities.js`, `features/imports/data.js`, tutorial, site público | Um só vocabulário |
| Salas, turmas, cursos | `services/room_service.py`, `class_service.py`, `course_service.py`, `resource_removal.py`; `pages/Rooms.jsx`, `ClassDetails.jsx`, `CourseDetails.jsx` | Edifício e diretores |

Os caminhos `domain/` e `infrastructure/` são relativos a `backend/app/scheduler/`.

### Factos do motor a respeitar

- `_preference_unavailability` já transforma Impossível em proibido e Evitar em desfavorável. As marcas novas mapeiam-se sem tocar na pesquisa: em branco é proibido, Adicionais é desfavorável.
- A omissão muda. Hoje uma linha em falta é Neutro. Passa a depender de o professor ter entregado ou não.
- O construtor avança período a período. Períodos de edifícios diferentes sobrepõem-se no tempo. A ocupação tem de ser por intervalo, como `room_free` já faz.
- A prioridade a quem tem pouca disponibilidade (D32 do motor) continua. Conta Aulas e Adicionais.

## Data or Request Flow

1. A direção cria o segundo edifício em `/config` e define a sua grelha.
2. Indica o edifício das turmas e salas que não são do primeiro. Por omissão são todas do primeiro.
3. Importa a disponibilidade, ou marca-a na grelha do professor.
4. Escreve os diretores de turma e de curso. As horas de cargo vêm da DSD.
5. Gera. O horário de cada professor mostra o edifício de cada aula e os cargos.

## Contracts and Invariants

| ID | Invariante |
| :--- | :--- |
| F3-I01 | Uma aula decorre numa sala do edifício onde a turma está nessa data. |
| F3-I02 | Um professor nunca tem duas aulas que se sobrepõem em minutos, em qualquer edifício. |
| F3-I03 | Num dia com dois edifícios: uma só troca, o tempo de viagem cumprido e o almoço completo. |
| F3-I04 | Uma aula nunca fica numa hora em branco de um professor que entregou disponibilidade. |
| F3-I05 | A semana 1 ou 2 de uma data depende só da data e da data de início do professor. |
| F3-I06 | Um cargo protegido nunca se sobrepõe a uma aula. |
| F3-I07 | Horas de aulas da semana ≤ horas disponíveis − parte do cargo que não pode ceder. |
| F3-I08 | Uma escola com um só edifício, sem cargos e com a disponibilidade convertida gera o mesmo horário que antes. |

### Identificadores

| Campo | Aponta para |
| :--- | :--- |
| `building_id` | a tabela nova de edifícios |
| `timeslot_id` | `timeslot.id`, que já pertence a uma grelha e por isso a um edifício |
| Código do edifício nos ficheiros | texto editável no edifício, como os outros códigos (M07) |

## States and Transitions

Disponibilidade de um professor: `sem proposta` (sempre disponível) -> `entregue`. Apagar todas as marcas volta a `sem proposta`, com confirmação.
Grelha de cada edifício: mantém `PENDING`, `ACTIVE` e o ciclo atual. Mudar a grelha de um edifício não mexe nos outros.

## Failure Modes

| Situação | Comportamento |
| :--- | :--- |
| Turma num dia sem sala possível no outro edifício | Erro antes de gerar, com a turma, o dia e o edifício |
| Professor sem tempo para viajar | As aulas ficam por colocar, com a causa "viagem entre edifícios" |
| Proposta com menos horas do que aulas | Aviso antes de gerar, não bloqueia |
| Duas propostas válidas com a mesma data | Pergunta qual usar |
| Reunião em cima de aulas já publicadas | Mostra as aulas afetadas e pede confirmação. Segue o modelo dos fluxos de estágio. |

## Cenários de risco

| ID | Perigo | Cenário | Resultado exato |
| :--- | :--- | :--- | :--- |
| F3-R01 | Horas diferentes | Aula das 09:00 às 10:00 num edifício e das 08:30 às 09:30 no outro, mesmo professor | Nunca no mesmo dia; o validador recusa com `RESOURCE_CONFLICT` |
| F3-R02 | Viagem curta | Fim às 12:25 num edifício, início às 12:30 no outro | Recusado |
| F3-R03 | Viagem e almoço | Fim às 12:25, 30 minutos de viagem e 60 de almoço | A primeira aula no outro edifício começa às 13:55 ou depois |
| F3-R04 | Ida e volta | Manhã na Sede, meio-dia no polo, fim da tarde na Sede | Recusado |
| F3-R05 | Turma noutro edifício | Turma do polo, quartas na Sede a partir de uma data | Antes da data, salas do polo; depois, salas e horas da Sede |
| F3-R06 | Conjunta | Duas turmas juntas, uma muda de edifício à quarta | Nenhuma aula conjunta à quarta |
| F3-R07 | Conversão | Professor com 2 Preferencial, 5 Neutro, 1 Evitar, 2 Impossível | 2 Aulas, 6 Adicionais, 2 em branco; mesmo horário |
| F3-R08 | Conversão | Professor sem Preferencial, com Neutro e Evitar | Neutro passa a Aulas; mesmo horário |
| F3-R09 | Omissão | Professor sem proposta | Elegível em todas as horas |
| F3-R10 | Omissão | Professor que entregou só segunda de manhã | Inelegível no resto da semana |
| F3-R11 | Alternância | Semana 1 com segunda, semana 2 em branco, início a 4 de janeiro | Aulas só em segundas alternadas, certas depois da pausa da Páscoa |
| F3-R12 | Alternância | O mesmo, gerando a partir de outra data | As mesmas segundas |
| F3-R13 | Cargo | 80 horas por ano, margem 50%, 20 horas livres na semana | No máximo 19 horas de aulas nessa semana |
| F3-R14 | Protegido | Cargo protegido à terça de manhã | Nenhuma aula à terça de manhã, mesmo que fiquem horas por colocar |
| F3-R15 | Reunião | Reunião com todos menos 3, numa data | Só esses 3 podem ter aulas a essa hora |
| F3-R16 | Nova grelha | Mudar a grelha do polo com aulas publicadas na Sede | As aulas da Sede não mudam; a proposta da Sede continua válida ou fica velha, nunca corrompida |
| F3-R17 | Isolamento | Edifício de outra escola num pedido | `404`, sem fuga |
| F3-R18 | Histórico | Mudar uma turma de edifício a meio do ano | As aulas passadas mantêm sala e hora |
| F3-R19 | Nada muda | Escola atual depois da migração | Mesmo horário nos fixtures de `lab/` (F3-I08) |
| F3-R20 | Substituto | Substituto noutro edifício sem tempo para viajar | Excluído, com a razão |

## Divisão proposta

| PR | Conteúdo | Notas |
| :--- | :--- | :--- |
| 1 | Marcas, conversão, alternância e almoço do professor (D17–D24, D27–D30) | Vocabulário em toda a aplicação, numa só entrega. `[MOTOR]` na omissão e na alternância. |
| 2 | `[MOTOR]` Edifícios, turmas que mudam e deslocações (D01–D16) | Primeiro o domínio e o validador, depois os três construtores, depois os ecrãs |
| 3 | Cargos, reuniões e diretores (D31–D40) | `[MOTOR]` só em D33 a D35 |
| 4 | Importar propostas (D25, D26) | Pequeno. Pode juntar-se ao PR 3. |

O PR 2 é o maior do programa. Se a interface não couber, sai num PR próprio com os edifícios escondidos até lá.

## Coexistência

A fase 4 precisa do edifício nas regras de almoço e nas janelas. Manter o edifício acessível a partir do período e não só da turma.
O guia [School Configuration](../02_domain_model/SCHOOL_CONFIGURATION.md) e a [API Reference](../05_backend_api/API_REFERENCE.md) mudam nesta fase.

## Verification Procedure

Além da [aceitação comum](README.md#aceitação-de-cada-fase):

1. Criar o segundo edifício com a grelha de `09_GRELHAS`. Pôr lá 2 turmas e 4 espaços.
2. Importar HO-DISP. Comparar: 69 propostas, 796 Aulas, 22 Adicionais e 123 Cargos.
3. Confirmar os avisos: professores ativos sem proposta e professores com menos horas do que aulas.
4. Gerar o ano. Verificar, com uma consulta à base de dados, zero violações de F3-I01 a F3-I06.
5. Abrir o horário de dois professores que trabalham nos dois edifícios e conferir as viagens à mão.
6. Registar horas por colocar, tempo e memória, e comparar com a fase 2.

## Passagem para a fase seguinte

**Contratos entregues** (caminhos em `backend/app/`; PR #317, #319–#330, #333, #334 e o do `S19`):

- Marcas: `availability.score` e `availability.week`, `teacher.availability_submitted`, `teacher.availability_alternation_start`, `teacher_lunch_preference` (migração `0017_availability_marks`); regras `mark_at` e `alternation_week` em `scheduler/domain/availability_marks.py`.
- Edifícios: `school_building`, `class_building_day`, `building_id` em `grid_version`, `room` e `class`, `organization_grid_settings.travel_minutes` (`0018_school_buildings`); `/api/v1/buildings` e `/api/v1/classes/{class_id}/building-days/`.
- Motor: `PlanningSnapshot.class_building_on` e `weekly_teaching_cap`, `capacity.rooms_for`, `scheduler/domain/travel.py` e `role_capacity.py`.
- Regra dos edifícios: uma marca só conta no seu edifício; um facto físico (aula, reunião, almoço, regra) nasce com `Unavailability.physical` e conta em todos. Os furos de um dia medem-se com `day_timeline`, no edifício das aulas.
- Cargos: `school_role_type`, `teacher_role`, `teacher_role_slot`, `school_meeting`, `school_meeting_teacher`, `director_teacher_id` em `class` e `course` (`0019_roles_meetings_directors`); `services/role_service.py` e `meeting_service.py`; `/api/v1/role-types`, `/role-settings`, `/teachers/{teacher_id}/roles` (e `/roles/week`), `/meetings` (e `/preview`).
- Tipos de sala: `POST /api/v1/room-types/{room_type_id}/merge`.
- Propostas: `services/availability_proposal_import.py`, `/api/v1/imports/availability-proposals/validate` e `/commit`.
- Aceitação local: `backend/scripts/school_acceptance.py --phase 3` (`school_acceptance_phase3.py`).

**Desvios:**

- Um dia completo sem edifício no ficheiro usa os edifícios onde o professor marcou células, ou todos.
- Uma proposta com alternância de duas semanas é recusada, porque o ficheiro não traz a data de início.
- A aceitação dá o tipo Normal às salas de um edifício onde ficam turmas e que não tem nenhuma sala Normal.
- Os cargos não protegidos calculam-se na leitura do horário, sem tabela de reservas.
- A aceitação com dados reais encontrou quatro defeitos do motor em escolas com dois edifícios com horas diferentes (`S19`). Os testes tinham horas iguais nos dois, ou nenhuma marca. Um cenário novo com edifícios usa horas diferentes e marcas num só edifício.

**Riscos abertos:**

- Uma semana letiva partida entre duas janelas da pesquisa pode gastar o limite de cargos na primeira (`placement_model.py`).
- No horário, um cargo não protegido só ocupa blocos inteiros: o resto das horas da semana, menor do que um bloco, não aparece.
- Remover uma reunião não repõe as aulas que ela retirou.
- O almoço não tem edifício: fica para a fase 4 (`W08`).
- No dia em que um professor muda de edifício, uma hora do outro edifício sem aula conta como furo, mesmo que seja a viagem.
- A nota da fase 2 diz 470 h por colocar na ronda 1. A soma contava um só módulo por unidade de ensino: o número real era maior. O resultado final (0 h) não muda.

**Medições** (aceitação local, dados reais, base descartável, início 4 jan., data preferencial 2 jul., limite 30 jul.):

- Ronda 1: `PARTIAL` em 586 s. 21 059 de 24 266 horas de turma colocadas (87%). Aprovar: 6 s.
- Ronda 2, com as 36 turmas autorizadas: `PARTIAL` em 267 s. 21 678 horas (89%). Aprovar: 35 s. Total da fase 3: 15 min.
- Por colocar: 2 588 h. 1 905 h são de módulos com professor inativo (`W01`); 683 h são falta de tempo do professor ou de horas em comum. Na fase 2 não havia marcas e ficavam 0 h.
- `F3-I01` a `F3-I06`: zero violações em 21 678 aulas, com 40 dias de professor em dois edifícios. `F3-I05` não tem dados: nenhum professor alterna.
- Memória máxima do processo: 523 MiB (516 MiB na fase 2).

## Source Map

- `backend/app/scheduler/infrastructure/snapshot.py`, `backend/app/scheduler/domain/capacity.py`
- `backend/app/services/grid_version_service.py`, `settings_service.py`, `teacher_service.py`
- `frontend/src/features/schoolConfig/`, `frontend/src/components/AvailabilityGrid.jsx`

## Related Documents

- [Fase 2 — Gerar o ano](PHASE_2_GENERATION.md)
- [Fase 4 — Regras do horário](PHASE_4_SCHEDULE_RULES.md)
- [WBS da fase 3](PHASE_3_BUILDINGS_AVAILABILITY_ROLES_WBS.md)
