# Fase 2 — Gerar o ano

## Purpose

A direção gera o ano mesmo que algumas turmas não caibam. Vê o que ficou de fora, porquê, e decide quem pode ter aulas depois da data preferencial.
**Mudanças:** M23, M24 e M34. **Programa:** [README](README.md).

## Intended Reader

O orquestrador da fase 2. É a fase com mais risco no motor.

## Prerequisites

- Fase 1 fechada. Confirmar C01, C02, C03 e C04 no código.
- Os dados da escola piloto importados no ambiente local.
- Ler antes: [Scheduler Engine](../03_scheduler_engine/README.md), [tech spec do motor](../03_scheduler_engine/SCHEDULER_V1_TECH_SPEC_V2.md), [Schedule Priorities](../03_scheduler_engine/SCHEDULE_PRIORITIES_TECH_SPEC.md) e o [registo de engenharia](../03_scheduler_engine/SCHEDULE_PRIORITIES_ENGINEERING_LOG.md).
- Skills: `cronos-scheduler`, `cronos-backend`, `cronos-frontend`.

### Leitura do handover

| Documento | Secção | Para |
| :--- | :--- | :--- |
| HO-01 | "DSD, execução e saldos", passos 1 a 5 | Ritmo e Progressão |
| HO-01 | "Motor, validação e autonomia", primeiro parágrafo | O que dizer quando a pesquisa para |
| HO-03 | PRO-01 a PRO-04; SOL-01/02; ensaio 3 | Aceitação |

## What the System Does

Origem: **(G)** responsável, **(H)** handover, **(D)** dados, **(T)** proposta técnica.

### Gerar mesmo que não caiba (M23)

| ID | Decisão |
| :--- | :--- |
| F2-D01 | (G) Uma turma que não cabe nunca impede as outras de ter horário. |
| F2-D02 | (T) O resultado passa a ter um terceiro caso de sucesso: **completo com horas por colocar** (`PARTIAL`). As horas por colocar são explícitas, por turma, disciplina, módulo e professor. |
| F2-D03 | (T) Primeiro tenta-se sempre o horário completo, como hoje. Só se não existir é que se aceita deixar horas de fora. Uma escola em que tudo cabe não nota diferença. |
| F2-D04 | (T) Quando não cabe tudo, o motor coloca o máximo de horas. Entre soluções iguais, reparte as horas em falta pelas turmas, para nenhuma ficar muito pior do que as outras. |
| F2-D05 | (T) As horas por colocar são as do fim da sequência. Os módulos continuam por ordem. |
| F2-D06 | (T) A direção pode aprovar uma proposta com horas por colocar. O ecrã mostra quantas são e de que turmas, e o botão diz o que se está a aprovar. |
| F2-D07 | (T) As horas por colocar voltam a entrar na geração seguinte. Nunca se transformam em dívida sozinhas. |
| F2-D08 | (H) A mensagem distingue três casos: não há tempo que chegue, o cálculo parou antes de acabar, os dados estão errados. O motor já os separa; falta mostrá-los com horas por colocar. |
| F2-D09 | (T) Erros de configuração continuam a parar a geração, por exemplo uma disciplina sem sala possível. Não são falta de tempo. |

### Depois da data preferencial (M34)

| ID | Decisão |
| :--- | :--- |
| F2-D10 | (G) Há três datas: início, fim preferencial e fim obrigatório. Já existem em `/config`. |
| F2-D11 | (G) O Cronos tenta encaixar tudo até ao fim preferencial. |
| F2-D12 | (G) As aulas entre o fim preferencial e o obrigatório só existem com autorização da direção. |
| F2-D13 | (G) A autorização dá-se turma a turma ou a todas de uma vez. Dar a todas é secundário. |
| F2-D14 | (T) A autorização é por ano letivo, guarda quem a deu e quando, e pode ser retirada. Retirar não mexe em aulas dadas e torna velha a proposta pendente. |
| F2-D15 | (T) A regra vale na primeira geração e nas atualizações. Hoje a primeira geração nunca passa a data, e a atualização passa sozinha só com um aviso. |
| F2-D16 | (T) O pedido de autorização nasce do resultado: "Estas 3 turmas precisam de mais 4 dias". A direção não tem de o procurar. |
| F2-D17 | (T) Se nem com autorização couber, aplica-se a F2-D02. |

### Progressão (M24)

| ID | Decisão |
| :--- | :--- |
| F2-D18 | (H) Uma página **Progressão** mostra, por turma, disciplina, módulo e professor: horas do ano, dadas, por dar, ritmo necessário, semanas que faltam e risco. |
| F2-D19 | (H) Ritmo necessário = horas por dar ÷ (dias letivos que faltam ÷ 5). Os dias letivos são os reais da turma: sem feriados, pausas nem FCT. |
| F2-D20 | (H) Uma turma com horas por dar e zero dias letivos aparece à parte, sem divisão por zero. |
| F2-D21 | (H) Os valores mostram uma casa decimal. Os cálculos não arredondam. |
| F2-D22 | (T) O risco tem três estados, em palavras: "Acaba a tempo", "Precisa de mais dias", "Não cabe". Cada um explica a causa: turma sem horas livres, professor sem horas livres ou módulo sem professor. |
| F2-D23 | (H) Com um horário publicado, as horas em falta = horas por dar menos aulas marcadas. Sem horário, a página diz que é uma estimativa. |
| F2-D24 | (T) A página abre com as turmas em risco primeiro. O detalhe por disciplina e módulo abre ao carregar na turma. |
| F2-D25 | (T) O professor aparece com a soma das suas turmas, contando uma vez as aulas conjuntas. |

### Fora do âmbito

O limite de 35 horas por semana (M14) é da fase 4. Nesta fase, o ritmo acima de 35 aparece na Progressão como informação, não como regra.
Os botões de melhoria da ferramenta do professor não se fazem (G10).

## Why the Behavior Exists

Com os dados da escola piloto, 9 das 36 turmas precisam de mais de 35 horas por semana para acabar a 2 de julho. Hoje isso significa nenhum horário para ninguém.
As regras das fases 3 e 4 apertam ainda mais. Sem esta fase, não se conseguem testar com dados reais.

## Components and Ownership

### Inventário

Medido em `44a6ba21`. A fase 1 já mudou parte disto.

| Área | Ficheiros | O que muda |
| :--- | :--- | :--- |
| Resultado e contratos | `domain/results.py`, `application/contracts.py`, `generation.py`, `recovery.py` | Novo resultado e horas por colocar |
| Porta de capacidade | `generation.py` (`generate_complete`), `recovery.py` (`repair_schedule`), `domain/capacity.py` (`aggregate_capacity_check`) | Deixa de devolver `INFEASIBLE` por falta de tempo; passa a informar |
| Candidato | `domain/candidate.py` (`CandidateSchedule`), `domain/projection.py` (`project_module_slices`, que já aceita `require_complete=False`) | Horas por colocar no contrato |
| Validador | `domain/candidate_validation.py` (`validate_candidate`, `_check_curriculum`, `COVERAGE_MISMATCH`) | Colocadas + por colocar = saldo |
| Construção | `infrastructure/constructive.py` (`construct_schedule`, `stop_before_period`), `recovery_construction.py`, `class_day_compaction.py`, `room_assignment.py` | Passagem que não desiste quando um recurso já não acaba |
| Pesquisa exata | `infrastructure/search.py`, `placement_model.py` (`sum credit = residual`), `annual_model.py` | Aceitar défice, ou ficar fora do caminho parcial |
| Data limite | `domain/capacity.py` (`eligible_periods`), `constructive.py` (`strict_window_periods`), `snapshot.py` (`_load_calendar`) | Limite por turma autorizada |
| Qualidade e prioridades | `domain/quality.py`, `priority_metrics.py`, `recovery.py` | Turma sem data de fim |
| Persistência | `infrastructure/proposals.py`, `jobs.py`, `queries.py`, `scheduler_v1_worker.py`, `infrastructure/models.py` | Guardar e devolver as horas por colocar |
| Progresso | `infrastructure/progress.py`, `operations.py` (`class_progress_map`), `services/dashboard_service.py`, `domain/dashboard_insights.py` | Base da Progressão |
| Interface | `pages/Schedules.jsx`, `components/schedules/DraftPanel.jsx`, `GenerationStatusPanel.jsx`, `KPISidebar.jsx`, `features/scheduling/data.js`, `components/appNavigation.js`, página nova | Aviso, autorização e Progressão |

Os caminhos do motor são relativos a `backend/app/scheduler/`.

### Factos do motor a respeitar

- O caminho de produção é a construção (`SCHEDULER_V1_STOP_AT_FIRST_COMPLETE` ligado). A pesquisa exata é o recurso, com um limite de variáveis por causa da memória.
- `_construct_pass` pára cedo quando um professor ou turma já não consegue acabar. No caminho parcial essa paragem não pode existir.
- O modelo exato ocupou 5,9 GB num caso de ano inteiro. Não alargar esse modelo para o caso parcial.
- `validate_candidate` é a única prova aceite. O resultado parcial passa pelo mesmo validador.

## Data or Request Flow

1. A direção carrega em gerar.
2. O motor tenta o ano completo até à data preferencial, com as turmas autorizadas até à obrigatória.
3. Se não couber, constrói com horas por colocar.
4. A proposta mostra as turmas em causa, as horas e os dias que faltam.
5. A direção escolhe: autorizar mais dias e gerar outra vez, ou aprovar assim.
6. A Progressão mostra o efeito até ao fim do ano.

## Contracts and Invariants

| ID | Invariante |
| :--- | :--- |
| F2-I01 | Para cada atribuição: minutos colocados + minutos por colocar = minutos por dar. O validador recusa qualquer outra soma. |
| F2-I02 | Um resultado com zero minutos por colocar é `COMPLETE`. Nunca `PARTIAL`. |
| F2-I03 | Se existe um horário completo que o motor hoje encontra, o resultado continua a ser esse. |
| F2-I04 | Uma aula depois da data preferencial só existe em turmas autorizadas. O validador verifica-o. |
| F2-I05 | Uma aula conjunta depois da data preferencial precisa da autorização de todas as turmas. |
| F2-I06 | Uma aula já publicada depois da data preferencial, de antes desta fase, não desaparece sozinha. A atualização pede a autorização. |
| F2-I07 | Uma paragem por tempo nunca se apresenta como falta de horas. |
| F2-I08 | A Progressão lê as horas de C04. Não recalcula horas dadas por outra via. |

### Dados novos

- Horas por colocar da versão: por atribuição e módulo, na versão do horário. Sem isso, a Progressão e a fase 6 teriam de as deduzir.
- Autorização: escola, ano letivo, turma, quem e quando. Única por turma e ano.

## States and Transitions

Proposta: `PENDING` com ou sem horas por colocar. O resto do ciclo mantém-se.
Autorização: `sem autorização` <-> `autorizada`. Cada mudança chama `record_scheduler_change`.

## Failure Modes

| Situação | O que a direção vê |
| :--- | :--- |
| Falta de horas da turma | "A turma X precisa de mais 12 horas do que cabem até 2 de julho." e o botão para autorizar |
| Falta de horas do professor | "O professor Y não tem horas livres para 8 aulas da turma X." e a ligação à disponibilidade |
| Tempo de cálculo esgotado | "O cálculo parou antes de acabar. Gere outra vez." Nunca com turmas culpadas |
| Dados errados | O erro de hoje, com a ligação ao sítio a corrigir |

## Cenários de risco

| ID | Perigo | Cenário | Resultado exato |
| :--- | :--- | :--- | :--- |
| F2-R01 | Uma turma a mais | 3 turmas, uma com mais 10 horas do que cabem | `PARTIAL`; as outras duas completas; 600 minutos por colocar só nessa turma |
| F2-R02 | Soma certa | O mesmo caso, com uma aula apagada do candidato à mão | O validador recusa com `COVERAGE_MISMATCH` |
| F2-R03 | Sem regressão | Todos os fixtures completos de `lab/` | `COMPLETE` e o mesmo horário que em `main` |
| F2-R04 | Falso parcial | Caso completo que a primeira passagem não encontra e a segunda encontra | `COMPLETE` |
| F2-R05 | Professor em falta de horas | Professor partilhado por 2 turmas, com horas a menos | As horas por colocar repartem-se pelas duas; a causa é o professor |
| F2-R06 | Autorização | Turma sem autorização que não cabe, depois autorizada | Primeiro `PARTIAL`; depois `COMPLETE`, com aulas depois da data só nessa turma |
| F2-R07 | Conjunta | Aula conjunta de A e B, só A autorizada | Nenhuma aula conjunta depois da data |
| F2-R08 | Atualização | Horário publicado, falta que atira horas para depois da data, sem autorização | `PARTIAL` com essas horas; nenhuma aula depois da data |
| F2-R09 | Retirar | Autorizar, publicar, retirar a autorização, atualizar | As aulas futuras depois da data saem; as dadas ficam |
| F2-R10 | Dívida | Aprovar com horas por colocar | Nenhuma dívida nova; as horas aparecem em "por colocar" |
| F2-R11 | FCT | Turma em FCT até ao fim do ano, com horas por dar | "Sem dias letivos", sem erro de divisão |
| F2-R12 | Ritmo | 80 horas em 36 semanas e 40 em 28 | Professor com 3,65 horas por semana (exemplo de HO-01) |
| F2-R13 | Paragem | Tempo esgotado a meio | `INCONCLUSIVE`; nenhuma turma acusada |
| F2-R14 | Aprovação | Aprovar uma proposta parcial com dados mudados entretanto | `STALE`, como hoje |
| F2-R15 | Carga real | 36 turmas, cerca de 1 000 horas cada, 9 que não cabem | Termina no tempo e na memória atuais; valores registados |

## Divisão proposta

| PR | Conteúdo | Notas |
| :--- | :--- | :--- |
| 1 | `[MOTOR]` Contrato, validador e construção com horas por colocar, atrás do resultado atual (D01–D05, D08, D09) | Só uma lane. Começa pelo validador (R02) e pela prova de não regressão (R03). |
| 2 | Persistência, aprovação e ecrã da proposta (D06, D07); autorização (D10–D17) | `[MOTOR]` no limite por turma |
| 3 | Progressão (D18–D25) | Independente do motor depois do PR 1. Pode correr em paralelo com o PR 2, noutra worktree. |

No PR 1, o orquestrador lê o diff do motor linha a linha, além da revisão independente.

## Coexistência

Atualizar no tech spec do motor: D10, D11 e a frase "A partial candidate never represents success".
Os fixtures de `lab/realistic_pilot.py` e `lab/typology.py` são a referência de não regressão. Criar um fixture com a forma da escola piloto: 36 turmas, vários professores por disciplina, 6 pares conjuntos e turmas que não cabem.

## Verification Procedure

Além da [aceitação comum](README.md#aceitação-de-cada-fase):

1. Gerar o ano da escola piloto, com arranque a 4 de janeiro de 2027, data preferencial 2 de julho e obrigatória 30 de julho. O resultado é um horário para as 36 turmas.
2. Comparar as turmas em risco com os [números de controlo](README.md#números-de-controlo). Sem o limite de 35 horas, o número pode ser menor. Explicar a diferença.
3. Autorizar as turmas em falta e gerar outra vez. Registar quantas horas ficam por colocar.
4. Conferir à mão a Progressão de 3 turmas e 2 professores contra a DSD e os sumários.
5. Registar o tempo e o pico de memória do worker.
6. Confirmar o ensaio 3 de HO-03, na parte de procura a mais num professor.

Nesta fase, o horário da escola piloto ainda não tem edifícios, cargos nem regras. Dizer isso ao responsável ao mostrar.

## Passagem para a fase seguinte

**Contratos entregues** (ficheiros em `backend/app/`, PR #301–#313):

- Resultado parcial: `allow_partial=True` no worker (`scheduler_v1_worker.py`). Construção em `scheduler/infrastructure/constructive.py` e `recovery_construction.py`. Causas em `scheduler/domain/diagnostics.py` (`DiagnosisCode`).
- Horas por colocar: tabela `scheduler_version_unplaced_v1` (`SchedulerVersionUnplacedV1`), por atribuição e módulo, na versão.
- Autorização de prazo: tabela `scheduler_class_deadline_authorization` e `services/scheduler_deadline_authorization_service.py`. Endpoints `GET/POST/DELETE /api/v1/scheduler/deadline-authorizations`. Última migração `0016_partial_and_deadline_auth`.
- Progressão: regra pura `scheduler/domain/progression.py` (`compute_progression`), leitura em `services/progression_service.py`, `GET /api/v1/progression` (só administrador) e página `/progression`.
- Aceitação local: `backend/scripts/school_acceptance.py --phase 2` com `--generation-start`, `--preferred-end` e `--hard-end`.

**Desvios:**

- A Progressão lê as indisponibilidades dos professores sem as validações da geração. Uma regra inválida não derruba a página.
- A aceitação muda as salas do tipo "Sala" da escola piloto para o tipo Normal antes de gerar. A importação cria "Sala" como tipo próprio e as disciplinas importadas pedem Normal (W14), por isso a geração para com `NO_ELIGIBLE_ROOM` (F2-D09).
- `progression_service.py` importa dois auxiliares privados de `snapshot.py` (`_load_blocked_dates`, `_resolve_grid_blocks`).

**Riscos abertos:**

- O motor coloca as aulas dos módulos cujo professor está inativo. A Progressão diz "Não cabe — Módulo sem professor" nessas turmas (F2-R23). Nos dados reais são 85 módulos com horas por dar, em 21 das 36 turmas. Estas turmas escondem também as que precisam de mais dias, porque "Não cabe" se sobrepõe. Decidir se a geração deve deixar estas horas por colocar.
- Uma escola tem de pôr as suas salas no tipo Normal, ou mudar o tipo das disciplinas, antes da primeira geração. Hoje é um passo manual em /rooms.
- Os Sumários têm 22 h numa turma com um código de módulo que, na DSD, pertence a outra disciplina. O Cronos não as recebe.

**Medições** (aceitação local, dados reais, base descartável, início 4 jan., data preferencial 2 jul., limite 30 jul.):

- Ronda 1: `PARTIAL` em 630 s. 36 turmas com aulas. 470 h por colocar em 9 turmas (causas: 44 por falta de horas da turma e 62 por falta de horas em comum). 9 turmas acima de 35 h/semana. Aprovar: 4 s.
- Ronda 2, com as 9 turmas autorizadas: `COMPLETE` em 978 s, 0 h por colocar, nenhuma turma acima de 35 h/semana. Aprovar: 30 s. Progressão: 0,5 s.
- Conferência automática: 36 turmas, zero diferenças entre a Progressão, a DSD e as horas recebidas. 24 266 aulas com o professor certo.
- Ensaio 3 de HO-03: dois dias sem disponibilidade para o professor mais carregado. Resultado `PARTIAL` em 145 s. 263 h desse professor por colocar (0 antes), causa "falta de horas do professor". Nenhum outro professor cobre as horas dele.
- Memória máxima do processo: 381 MiB depois da ronda 1, 505 MiB depois da ronda 2, 516 MiB no fim. Total da fase 2: 30 min.

## Source Map

- `backend/app/scheduler/application/generation.py`, `recovery.py`
- `backend/app/scheduler/domain/candidate.py`, `candidate_validation.py`, `capacity.py`
- `backend/app/scheduler/infrastructure/constructive.py`, `recovery_construction.py`, `search.py`
- `frontend/src/pages/Schedules.jsx`, `frontend/src/components/schedules/`

## Related Documents

- [Fase 1 — Dados da escola](PHASE_1_SCHOOL_DATA.md)
- [Fase 3 — Edifícios, disponibilidade e cargos](PHASE_3_BUILDINGS_AVAILABILITY_ROLES.md)
- [Server Memory Audit](../09_ops_observability/SERVER_MEMORY_AUDIT_2026-10-18.md)
