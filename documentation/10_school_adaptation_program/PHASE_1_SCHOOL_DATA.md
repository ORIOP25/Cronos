# Fase 1 — Dados da escola

## Purpose

A direção carrega os ficheiros que já usa e o Cronos fica com a escola completa: professores, módulos, horas e aulas já dadas.
**Mudanças:** M01–M07 e M33. **Programa:** [README](README.md).

## Intended Reader

O orquestrador da fase 1. Os implementadores recebem dele só o que precisam.

## Prerequisites

- Fase 0 fechada: CI verde num pull request de código e Railway confirmada.
- Ler antes: [Professional Education](../02_domain_model/PROFESSIONAL_EDUCATION.md), [Members and Access](../02_domain_model/MEMBERS_AND_ACCESS.md), [Bulk Import CSV](../07_data_and_seed/BULK_IMPORT_CSV.md), [Class Module Selection](../02_domain_model/CLASS_MODULE_SELECTION_TECH_SPEC.md) e [Joint Lessons](../02_domain_model/JOINT_LESSONS_TECH_SPEC.md).
- Skills: `cronos-backend`, `cronos-domain`, `cronos-frontend`, `cronos-scheduler`, `cronos-operations`.

### Leitura do handover

| Documento | Secção | Para |
| :--- | :--- | :--- |
| HO-01 | "DSD, execução e saldos" | Titulares, saldos, agregações, estimativas |
| HO-02 | Tabela de ficheiros e "Particularidades" | Colunas e casos estranhos |
| HO-03 | SAL-01 a SAL-05; ensaio 1 | Aceitação |
| HO-DSD | Folhas DSD, Matrizes, Disciplinas Agregadas, Abreviaturas | Formato |
| HO-SUM | Folha Sumários | Só para preparar a aceitação. O Cronos não lê este ficheiro. |
| HO-CFG | `turmas`, `05_AGREGACOES` | Alunos por turma e pares certos, para conferir |

## What the System Does

Origem de cada decisão: **(G)** responsável, **(H)** handover, **(D)** deduzido dos dados, **(T)** proposta técnica que o orquestrador pode mudar com razão escrita.

### Professores (M02)

| ID | Decisão |
| :--- | :--- |
| F1-D01 | (G) O número de processo identifica o professor nos ficheiros. É texto, guarda zeros à esquerda, é único por escola e é opcional. |
| F1-D02 | (G) O email só é obrigatório para quem tem acesso à aplicação. Quem tem acesso continua a entrar por email, como hoje. |
| F1-D03 | (T) Um professor sem acesso (`scheduler_only`) pode existir sem conta. `organization_membership.account_id` passa a aceitar nulo, só nesse modo. Nunca inventar um email. |
| F1-D04 | (T) Dar acesso a um professor sem email pede o email nesse momento e liga a conta ao mesmo professor. |
| F1-D05 | (H) Um professor inativo na DSD entra arquivado. Serve para o histórico e não aparece nas listas do dia a dia. |

### Currículo por turma (M03, M04, M05)

| ID | Decisão |
| :--- | :--- |
| F1-D06 | (G) Cada módulo de uma turma pode ter o seu professor, as suas horas e a sua ordem. |
| F1-D07 | (T) Estes valores vivem em `class_subject_module`. Um valor vazio herda: o professor, da disciplina da turma; as horas e a ordem, do catálogo. As escolas atuais não mudam nada. |
| F1-D08 | (T) `curricular_assignment` passa a ser única por turma + disciplina + professor (C01). |
| F1-D09 | (D) A ordem dos módulos só obriga dentro do mesmo professor. Módulos de professores diferentes correm em paralelo. Na escola piloto, em 87 de 99 disciplinas com vários professores e dois ou mais módulos dados, os módulos já se intercalam. |
| F1-D10 | (H) Ao mudar o professor de um módulo, as horas que faltam passam para o novo. As aulas dadas ficam com quem as deu. |
| F1-D11 | (T) `scheduler_lesson_v1` guarda o professor da aula (C02). A migração preenche as aulas existentes com o professor atual da atribuição. |
| F1-D12 | (T) Para a mudança a meio de um módulo, reutilizar o fecho que já existe para módulos retirados (`close_retired_modules`): a atribuição antiga fecha nas horas dadas e a nova fica com o resto. |
| F1-D13 | (D) Em cada módulo conjunto, o professor é o mesmo em todas as turmas. Módulos conjuntos diferentes podem ter professores diferentes, e os módulos separados também. Substitui a regra J06 das junções. |

### Importar a DSD (M01, M07)

| ID | Decisão |
| :--- | :--- |
| F1-D14 | (G) A página `/imports` aceita os ficheiros da escola tal como saem, em `.xlsx`. Os modelos CSV do Cronos continuam para as outras escolas. |
| F1-D15 | (T) O ficheiro reconhece-se pelas folhas e cabeçalhos, como já acontece com os CSV. Não há escolha de tipo. |
| F1-D16 | (H) As colunas leem-se pelas posições de HO-02, e os cabeçalhos são validados. Um cabeçalho diferente é um erro com a célula e o valor esperado. |
| F1-D17 | (D) Na folha Matrizes, o professor vem pelo nome e não pelo número. Liga-se à folha DSD pelo nome exato. Nomes repetidos ou desconhecidos são erro de linha. |
| F1-D18 | (D) A turma é `Ano` + `Curso`, por exemplo `10` + `ABC-G01`. A ordem dos módulos é a ordem das linhas em cada turma e disciplina. |
| F1-D19 | (D) Um módulo com zero horas é dado em conjunto com outra turma. A outra turma deduz-se: é a única do mesmo ano que tem todos os módulos a zero desta, com horas e com o mesmo professor. Acertou nos 6 pares. Se não houver exatamente uma, a pré-visualização pergunta. |
| F1-D20 | (T) As horas do módulo conjunto são as da turma que as tem. |
| F1-D21 | (T) As turmas que ainda não existem aparecem numa só tabela da pré-visualização, que pede o número de alunos. |
| F1-D22 | (H) A carga da DSD tem de ser igual à soma dos módulos de cada professor. Uma diferença é um aviso com os dois valores. |
| F1-D23 | (T) Importar de novo atualiza o plano. Mostra primeiro o que muda: módulos novos, retirados, com outras horas ou com outro professor. Nunca apaga horas dadas. |
| F1-D24 | (H) Um módulo cujo professor está inativo ou em falta entra como aviso. O módulo existe, sem professor, e a direção tem de o resolver antes de gerar. |
| F1-D25 | (T) Turma, disciplina, sala e professor têm um código do eSchooling, editável. O do professor é o número de processo. O da disciplina pode ser diferente numa turma. A folha Abreviaturas preenche os das disciplinas. |

### Horas dadas (M06)

O responsável rejeitou a importação de sumários a 15 de dezembro de 2026. As decisões D26 a D35 substituem as anteriores com os mesmos números.

| ID | Decisão |
| :--- | :--- |
| F1-D26 | (G) Com os sumários desligados, uma aula do horário publicado conta como dada quando a sua hora de fim passa, se ninguém comunicou uma falta. Com os sumários ligados, nada muda. |
| F1-D27 | (G) Uma falta por decidir não conta e espera pela direção. Um furo confirmado não dá horas e cria dívida. Uma aula de substituição ou de recuperação que passou conta e salda a dívida mais antiga. |
| F1-D28 | (T) Uma falta decidida como "dada" conta. Uma falta anulada deixa de existir: a aula volta a contar. |
| F1-D29 | (T) A contagem **grava-se**, com o mesmo registo e a mesma origem de uma aula registada por um professor, e com a marca "contada automaticamente". Assim a dívida, o progresso, o painel e o gerador leem o número que já leem hoje. |
| F1-D30 | (T) A contagem corre de hora a hora e antes de cada operação que depende dela: gerar, aprovar um horário, mudar a grelha, acertar horas, mudar o professor de um módulo, mudar os interruptores. |
| F1-D31 | (T) Uma falta comunicada depois de a aula contar retira essas horas com um registo contrário. A dívida só nasce quando a direção decide. |
| F1-D32 | (T) Desligar os sumários a meio do ano conta as aulas passadas sem registo, incluindo as rejeitadas. A escola vê quantas são e confirma. Voltar a ligar conta primeiro o que já passou, mantém essas horas e só pede registo das aulas seguintes. |
| F1-D33 | (G) Uma escola que começa a meio do ano carrega as **horas dadas antes do Cronos**, por módulo, num modelo que o Cronos entrega já preenchido com turma, disciplina, módulo e horas do módulo. Só falta escrever a coluna "Horas já dadas". |
| F1-D34 | (T) "Antes do Cronos" é tudo o que foi dado até à véspera da primeira aula do primeiro horário publicado. As aulas do horário somam-se a esse valor e nunca o repetem. O ecrã diz a data. |
| F1-D35 | (T) Carregar o modelo outra vez corrige os valores. Uma célula vazia não muda nada; zero apaga. Depois, um acerto pontual faz-se no ecrã da turma, como hoje. |

### Interruptores (M33)

| ID | Decisão |
| :--- | :--- |
| F1-D36 | (G) Em `/config`, a escola liga ou desliga **Sumários no Cronos** e **Aprovação de aulas**. Nascem ligados, como hoje. |
| F1-D37 | (T) Com os sumários desligados, a aprovação fica desligada também. O professor vê o horário, mas não regista aulas. |
| F1-D38 | (T) Com a aprovação desligada e os sumários ligados, "Aula dada" conta logo. |
| F1-D39 | (T) Com os sumários desligados, só as faltas por decidir bloqueiam a geração. O painel deixa de mostrar sumários em falta e aulas por aprovar. |
| F1-D40 | (T) Desligar com aulas por aprovar é recusado, com a lista do que falta decidir. |

### Fora do âmbito

Disponibilidades, cargos e salas por ficheiro: fase 3. Componente da disciplina (tecnológica ou não): fase 4. Calendário por ficheiro: fora do programa.

## Why the Behavior Exists

Ninguém na direção vai passar à mão 1 476 linhas de módulos e registar depois, uma a uma, as aulas que já estão no eSchooling.
Uma escola que não regista sumários no Cronos precisa, mesmo assim, de horas dadas certas. Sem elas, cada atualização do horário voltaria a planear aulas já dadas.
Com um só professor por disciplina, o Cronos não consegue representar 129 das 436 disciplinas de turma.

## Components and Ownership

### Inventário de leitores e escritores

Medido em `44a6ba21`. Voltar a medir ao escrever o WBS.

| Área | Ficheiros | O que muda |
| :--- | :--- | :--- |
| Conta do professor (`account_id`, email) | `services/member_service.py` (47 usos), `member_webhook_service.py`, `member_reconciliation_service.py`, `member_access_operation_service.py`, `bulk_import_service.py`, `session_bootstrap_service.py`, `teacher_service.py`, `api/deps.py` | Aceitar professor sem conta |
| Professor da disciplina (`ClassSubjectLink.teacher_id`) | `scheduler/infrastructure/curriculum.py`, `services/class_service.py`, `joint_lesson_service.py`, `member_service.py`, `preflight_service.py`, `scheduler_fingerprint_service.py`, `school_readiness_service.py`, `teacher_service.py` | Ler o professor por módulo |
| Atribuição única por turma e disciplina | `scheduler/infrastructure/snapshot.py` (`_assignment_ids_by_class_subject`), `occurrences.py`, `operations.py`, `progress.py`, `curriculum.py` | Pode haver várias por turma e disciplina |
| Horas e ordem do catálogo (`Module.required_minutes`, `Module.order`) | `curriculum.py`, `progress.py` (`_catalogue_modules`, `_catalogue_requirements`), `operations.py`, `class_service.py`, `dashboard_service.py`, `grid_change_service.py`, `preflight_service.py`, `scheduler_fingerprint_service.py`, `school_readiness_service.py` | Ler por turma |
| Professor de uma aula passada | `occurrences.py`, `operations.py`, `queries.py`, `dashboard_service.py`, `lesson_approval_service.py`, `schedule_service.py`, `public_timetable_service.py` | Ler da aula |
| Junções | `scheduler/domain/teaching_units.py` (`_shared_teacher`), `services/joint_lesson_policy.py`, `joint_lesson_service.py` | Professor por módulo conjunto |
| Registo de horas dadas | `progress.py` (`record_execution`, `load_executed_minutes`), `operations.py` (`adjust_class_progress`), `candidate.py` (`split_consumed_lessons`), `snapshot.py` (`split_version_history`), `occurrences.py` (`_decide_line`, `cancel_occurrence`), `proposals.py`, `school_year_reset_service.py` | Contar as aulas passadas; horas antes do Cronos |
| Bloqueio por revisões pendentes | `jobs.py` (`count_pending_reviews`), `queries.py`, `dashboard_service.py` | Respeitar os interruptores |
| Interface | `pages/BulkImport.jsx`, `features/imports/data.js`, `pages/Members.jsx`, `ClassSubjects.jsx`, `ClassDetails.jsx`, `MySchedules.jsx`, `LessonApprovals.jsx`, `features/schoolConfig/`, `components/appNavigation.js`, tutorial | Novos campos e estados |

Caminhos relativos a `backend/app/` e `frontend/src/`.

### Dependências novas autorizadas

`openpyxl` para ler `.xlsx`, em modo só de leitura, e `defusedxml` para o proteger. Nenhuma outra.

## Data or Request Flow

1. A direção arrasta a DSD para `/imports`.
2. O Cronos mostra o que reconheceu, o que vai mudar, os avisos e os erros. Nada é gravado.
3. A direção preenche o que falta, por exemplo os alunos das turmas novas, e confirma.
4. O Cronos grava tudo ou nada, numa transação, e regista a mudança do horário.
5. Se o ano já começou, a direção descarrega o modelo das horas já dadas, preenche uma coluna e carrega-o. Faz isto uma vez.
6. Com os sumários desligados, as aulas contam sozinhas à medida que passam. A direção só comunica e decide faltas.

## Contracts and Invariants

| ID | Invariante |
| :--- | :--- |
| F1-I01 | Para cada turma e módulo, as horas dadas nunca passam as horas do módulo nessa turma. Uma aula sem espaço no módulo fica no histórico sem horas, com aviso. |
| F1-I02 | Para cada turma e módulo, a soma das horas em todas as atribuições é igual às horas do módulo nessa turma. |
| F1-I03 | A mesma hora de aula conta uma vez, venha de um registo, da contagem automática, das horas antes do Cronos ou de um acerto manual. |
| F1-I04 | Mudar o professor, as horas ou a ordem nunca altera uma aula passada nem um crédito. |
| F1-I05 | Reduzir as horas de um módulo abaixo das já dadas é recusado, com os dois valores. |
| F1-I06 | A pré-visualização não grava nada. A confirmação volta a validar no servidor. |
| F1-I07 | Um professor sem conta nunca chega à Clerk: sem convite, sem operação, sem reconciliação. |
| F1-I08 | O ficheiro original não fica guardado. Guarda-se o nome, a data, o resumo criptográfico e os totais de cada importação. |

### Identificadores

| Campo | Aponta para |
| :--- | :--- |
| `class_id` | `class.id` |
| `class_subject_link_id` | `class_subject_link.id` |
| `assignment_id` | `curricular_assignment.id` |
| `teacher_id` | `teacher.id`, nunca o número de processo nem a conta |
| Número de processo | texto em `teacher`, só para ligar ficheiros |

### Limites de ficheiros

O limite atual dos CSV é 1 MB e 5 000 linhas por ficheiro (`bulk_import_policy.py`). Chega para o modelo das horas já dadas, com 1 476 linhas na escola piloto.
Definir limites próprios para `.xlsx`: tamanho do ficheiro, tamanho depois de descomprimido e número de linhas. Um ficheiro acima do limite é recusado antes de ser lido.
Não subir o limite geral de 8 MiB do pedido.

## States and Transitions

Aula do horário publicado, com os sumários desligados:

| De | Acontece | Para | Horas |
| :--- | :--- | :--- | :--- |
| Por dar | A hora de fim passa, sem falta | Dada, contada automaticamente | Somam |
| Por dar ou dada | Falta comunicada | Falta por decidir | Saem, se já contavam |
| Falta por decidir | Direção: "furo" | Furo | Não contam; nasce a dívida |
| Falta por decidir | Direção: "substituição" | Substituída | Contam na disciplina de quem substitui, quando essa hora passa |
| Falta por decidir ou furo | Direção: "dada", ou falta anulada | Dada | Somam; a dívida desaparece |

## Failure Modes

| Situação | Comportamento |
| :--- | :--- |
| Folha ou coluna em falta | Erro com o nome da folha e a célula. Nada se grava. |
| Professor da matriz que não está na DSD | Erro de linha com o nome |
| Par de turmas conjuntas ambíguo | Pergunta na pré-visualização, guardada para a próxima vez |
| Horas já dadas acima das horas do módulo | Erro de linha com a turma, o módulo e os dois valores. Nada se grava. |
| Aula passada que já não cabe no módulo | Histórico sem horas, com aviso. A geração não falha. |
| A contagem automática falha numa escola | As outras escolas continuam. A hora seguinte recupera o atraso. |
| Aula conjunta já começada | A primeira importação da DSD pode criar junções com módulos começados. Hoje a regra J19 recusa-o. |

## Cenários de risco

Cada cenário é um teste que falha primeiro. Nos sítios indicados, usar base de dados real.

| ID | Perigo | Cenário | Resultado exato |
| :--- | :--- | :--- | :--- |
| F1-R01 | Vários professores | Disciplina com módulos M1, M2 do professor A e M3 do B, em paralelo | Duas atribuições; o horário é `COMPLETE`; M1 acaba antes de M2; M3 pode começar no primeiro dia |
| F1-R02 | Horas por turma | O mesmo módulo com 25 horas numa turma e 50 noutra | Cada turma fica com as suas horas no plano, no progresso e no painel |
| F1-R03 | Mudança de professor | Módulo de 25 horas com 10 dadas por A; passa para B | B tem 15 horas por dar; as 10 aulas passadas mostram A; o progresso da turma continua em 10 de 25 |
| F1-R04 | Reversão | Passar o módulo de A para B e de volta para A | Horas por dar e dadas iguais ao início; nenhum crédito duplicado |
| F1-R05 | Professor sem conta | Importar um professor só com número e nome, correr a reconciliação e gerar | Fica sem conta, sem convite, e o horário usa-o |
| F1-R06 | Dar acesso | Dar acesso a esse professor com um email | Mesmo `teacher.id`, mesmas aulas, convite enviado |
| F1-R07 | Contagem | Sumários desligados; 20 aulas de 60 minutos passadas, uma com falta por decidir | 19 horas dadas, 1 falta à espera, dívida 0 |
| F1-R08 | Repetição | Correr a contagem duas vezes seguidas | Segunda vez: zero registos novos |
| F1-R09 | Falta tardia | Aula já contada; três dias depois comunica-se a falta e a direção decide "furo" | Menos 60 minutos dados ao comunicar; 60 de dívida ao decidir; o histórico mantém os dois registos |
| F1-R10 | Sumários ligados | Aula passada sem registo, numa escola com sumários | Não conta, como hoje |
| F1-R11 | Conjunta | Módulo conjunto de duas turmas, uma delas com falta | A presente soma 60 minutos e a outra zero; o professor ocupa uma hora |
| F1-R20 | Falta anulada | Furo com 60 minutos de dívida, depois anulado | A aula conta 60 minutos; dívida 0 |
| F1-R21 | Um só número | 10 aulas contadas, 1 furo e 5 horas antes do Cronos | Turma, painel e gerador leem 15 horas dadas e 1 hora de dívida |
| F1-R12 | Dedução do par | Duas turmas possíveis para o par | A pré-visualização pergunta e não grava |
| F1-R13 | Nova importação | Segunda DSD retira um módulo com horas dadas | O módulo fecha nas horas dadas; não desaparece |
| F1-R14 | Isolamento | Duas escolas com o mesmo número de processo e os mesmos códigos | Nenhuma mistura; `integration` com RLS |
| F1-R15 | Interruptor | Desligar sumários com uma aula por aprovar | Recusado, com a aula identificada |
| F1-R16 | Interruptor | Sumários desligados, falta sem decisão | A geração continua bloqueada pela falta |
| F1-R17 | Nada muda | Escola atual, sem usar nada de novo | Os fixtures de `lab/` dão o mesmo horário, aula a aula |
| F1-R18 | Ficheiro hostil | `.xlsx` que descomprime para centenas de MB | Recusado antes de ler as linhas |
| F1-R19 | Substituição | Outro professor da mesma disciplina, com outro módulo | Continua a ser recusado nesta fase. A fase 5 muda-o (M27). |

## Divisão proposta

Quatro pull requests, por esta ordem. O WBS fecha os slices e os ficheiros.

| PR | Conteúdo | Porque pode entrar sozinho | Notas |
| :--- | :--- | :--- | :--- |
| 1 | Professor com número de processo e sem conta (D01–D05), interruptores (D36–D40) | Campos novos, opcionais; interruptores ligados como hoje | `member_service.py` é delicado: seguir o ledger da Clerk |
| 2 | `[MOTOR]` Currículo por turma e professor por módulo (D06–D13) | Valores vazios herdam o atual; F1-R17 prova-o | A parte mais arriscada da fase. Uma só lane. |
| 3 | Importar a DSD e códigos (D14–D25) | Novo tipo de ficheiro em `/imports` | Cria o gerador de ficheiros inventados com a forma da DSD |
| 4 | `[MOTOR]` Contar as aulas passadas e carregar as horas antes do Cronos (D26–D35) | Com os sumários ligados e sem modelo carregado, nada muda | Mexe no registo de horas: testar com horário publicado e 1 050 horas por turma |

Dentro de cada PR, a lane 0 trata de `models.py`, `schemas.py` e da migração.
A partir do 3, cada linha é um grupo de pull requests pequenos. A linha 4 divide-se nos grupos 4 e 5 do WBS. Ver [Trabalho de uma fase](README.md#trabalho-de-uma-fase).

## Coexistência

- Os pull requests abertos #129, #130 e #142 são specs antigas já entregues. Não os usar.
- A primeira migração é a seguinte à `0011`. Confirmar o número ao começar.
- O tutorial usa `Members`, `ClassSubjects` e `LessonApprovals`. Atualizar `tutorialApiAdapter.js`.

## Verification Procedure

Além da [aceitação comum](README.md#aceitação-de-cada-fase):

1. Importar a DSD real, pela interface. Comparar: 92 professores (65 ativos), 36 turmas, 1 476 módulos de turma, 6 pares conjuntos deduzidos, 29 877 horas de professor, 32 592 horas de turma e zero diferenças de carga.
2. Preencher o modelo das horas já dadas, fora do repositório, com os totais por módulo de HO-SUM até 7 de dezembro de 2026. Carregar e comparar: 8 326 horas dadas e nenhum módulo acima das suas horas.
3. Importar os dois outra vez. O resultado é zero alterações.
4. Com um horário publicado localmente e os sumários desligados, avançar o relógio quatro semanas. Comparar as horas dadas com as aulas passadas menos as faltas, na turma, no painel e na atualização seguinte.
5. Escrever em `/config` o calendário de HO-CAL: períodos, pausas, feriados e os dois fluxos de FCT. As fases seguintes precisam dele.
6. Confirmar o ensaio 1 de HO-03.

A importação real precisa de salas e de alunos por turma. Vêm de HO-CFG: passar as salas para o modelo CSV do Cronos, fora do repositório, e escrever os alunos na pré-visualização.

## Passagem para a fase seguinte

**Contratos entregues** (ficheiros em `backend/app/`):

- C01: `curricular_assignment` única por turma + disciplina + professor (`uq_curricular_assignment_class_subject_teacher`). Regras puras em `scheduler/domain/class_curriculum.py`; `build_teaching_units` em `scheduler/domain/teaching_units.py` divide as junções por professor.
- C02: `scheduler_lesson_v1.teacher_id`, `NOT NULL`. `ScheduledLesson.teacher_id` e `hand_over_future_lessons` em `scheduler/domain/candidate.py`.
- C03: `class_subject_module.teacher_id`, `required_minutes`, `order`. Leitura única em `scheduler/infrastructure/class_modules.py` (`load_class_modules`).
- C04: origens `lesson-log:`, `substitution:`, `manual-adjust:` e `opening:{ano}:{turma}:{módulo}`. A contagem é `settle_past_lessons` em `scheduler/infrastructure/planned_credit.py`, com a coluna `counted_automatically`.
- Contagem de hora a hora: tarefa `scheduler.v1.settle_planned_credit` (`scheduler_recovery_worker.py`). Corre também antes de gerar, aprovar, mudar a grelha, acertar horas, mudar o professor de um módulo, abrir um estágio e mudar os interruptores.
- Importação: `school_plan_service` (DSD `.xlsx`), `opening_hours_service` (horas antes do Cronos), tabela `school_import`.
- Erro público `lesson_credit_confirmation_required` (409), com `lessons` e `minutes`.

**Desvios:**

- Um professor pode comunicar falta numa aula contada automaticamente, com qualquer interruptor (decisão do responsável).
- `absent_class_ids` aceita `OCCURRENCE` numa aula conjunta: só as turmas indicadas ficam com falta.
- Mudar os sumários com uma geração em fila ou a correr é recusado (409 `conflict`).
- `count_pending_reviews` só conta versões `ACTIVE`.

**Riscos abertos:**

- Uma dívida decidida antes de contarem aulas anteriores é paga por essas aulas. Com a contagem de hora a hora não acontece no uso normal.
- As salas com zero lugares são recusadas na importação (4 de 39 nos dados reais, todas inativas ou exteriores). A escola tem de as corrigir ou excluir.
- A geração com os dados reais não foi pedida nesta fase. O cenário `pilot-real` do `lab/` acabou `INCONCLUSIVE` aos 60 s. A fase 2 trata disto.

**Medições** (aceitação local, dados reais, base descartável):

- DSD: validar 0,7 s, gravar 5,9 s. Horas já dadas: validar 0,2 s, gravar 8,7 s. Contar 5 semanas de uma turma: 0,08 s. Escala de 5 400 aulas em 36 turmas: 10,9 s (teste F1-R46).
- Controlos: 92 professores (65 ativos), 36 turmas, 1 476 módulos (166 a zero), 6 pares e 47 disciplinas conjuntas, 29 877 e 32 592 horas, carga sem diferenças, 88 módulos com professor inativo, 12 disciplinas conjuntas com vários professores, 29 módulos conjuntos com horas diferentes (86 h), 8 326 horas dadas, nenhum módulo acima do previsto. Segunda importação: zero alterações.
- Ensaio 1 de HO-03: linhas trocadas não mudam identidades; duplicados são recusados com a célula.
- Gerador no `lab/`: `scale-3` 0,03 s e 118 MiB; `pilot-real` 171 MiB até ao limite de 60 s.

## Source Map

- `backend/app/scheduler/infrastructure/curriculum.py`, `progress.py`, `snapshot.py`
- `backend/app/services/bulk_import_policy.py`, `bulk_import_service.py`, `member_service.py`, `joint_lesson_service.py`
- `backend/app/api/v1/endpoints/imports.py`
- `frontend/src/pages/BulkImport.jsx`, `ClassSubjects.jsx`, `Members.jsx`

## Related Documents

- [WBS da fase 1](PHASE_1_SCHOOL_DATA_WBS.md)
- [Fase 2 — Gerar o ano](PHASE_2_GENERATION.md)
- [Lesson Approval and Progress](../04_operational_features/LESSON_APPROVAL_AND_PROGRESS.md)
- [Data Model](../01_system_architecture/DATA_MODEL.md)
