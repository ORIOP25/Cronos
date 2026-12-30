# Fase 6 — Entregar

## Purpose

A direção publica as próximas semanas, passa-as para o eSchooling e imprime os horários. No fim desta fase, a escola pode usar o Cronos a sério.
**Mudanças:** M30–M32, dois restos da fase 5 e um defeito da geração. **Programa:** [README](README.md). **Execução:** [WBS](PHASE_6_DELIVERY_WBS.md).

**Estado:** aprovada, 29 de dezembro de 2026. **Base:** `main` em `08e37ee0`, última migração `0028_free_rooms_link`.

## Intended Reader

O pro que implementa a fase 6, os agentes light e o revisor.

## Prerequisites

- Fase 5 fechada. A passagem está confirmada no [WBS](PHASE_6_DELIVERY_WBS.md#passagem-da-fase-5).
- Pergunta A01: o modelo oficial do eSchooling. Sem ele, só a funcionalidade 7 não começa.
- Ler antes: [School Configuration](../02_domain_model/SCHOOL_CONFIGURATION.md), [Public Class Timetable](../02_domain_model/PUBLIC_CLASS_TIMETABLE_TECH_SPEC.md), [Design System](../06_frontend_ux/DESIGN_SYSTEM.md).
- Skills: `cronos-backend`, `cronos-scheduler`, `cronos-frontend`, `cronos-operations`.

### Leitura do handover

| Documento | Secção | Para |
| :--- | :--- | :--- |
| HO-01 | "PDFs, CDV e publicação" | Tudo |
| HO-01 | Primeira secção, "três datas independentes" | Horizonte e vigência. O corte não se aplica: o Cronos não importa sumários |
| HO-02 | "CDV" | As 8 colunas conhecidas |
| HO-03 | EXP-01 a EXP-05; ensaio 5 | Aceitação |

## What the System Does

Origem: **(G)** responsável, **(H)** handover, **(T)** proposta técnica.

### Publicar por períodos (M30)

| ID | Decisão |
| :--- | :--- |
| F6-D01 | (G) O ano está todo planeado. A direção vê o ano inteiro. |
| F6-D02 | (G) A direção publica as próximas 4 semanas com um clique. Pode escolher outra data para o último dia. |
| F6-D03 | (G) Professores, alunos e o link público veem só as semanas publicadas. |
| F6-D04 | (T) **Publicar por períodos** é uma opção da escola, em `/config`. Nasce desligada. Desligada, tudo fica visível e protegido como hoje. |
| F6-D05 | (G) Gerar de novo não mexe nas semanas publicadas. Só mudam com faltas, substituições e edição à mão. Exceção: F6-D33. |
| F6-D06 | (T) O período publicado junta-se à janela de estabilidade. Uma aula está protegida se estiver numa ou noutra. |
| F6-D07 | (T) O período publicado não tem buracos: tudo até ao último dia publicado está visível. O seguinte começa no dia a seguir. Se já acabou há semanas, publicar abre também essas semanas passadas. |
| F6-D08 | (T) O painel avisa quando faltam 7 dias ou menos para o período acabar, e depois de ter acabado. Com o ano publicado até ao fim, não avisa. |
| F6-D09 | (T) Publicar pede um horário aprovado. Com faltas por decidir nessas semanas ou horas por colocar no ano, é permitido. O Cronos diz quantas são. |
| F6-D10 | (T) Só se retiram semanas que ainda não começaram. A última semana do ano pode publicar-se mesmo já começada. |
| F6-D33 | (G, 29 dez. 2026) Uma aula publicada que deixou de ser possível sai na geração seguinte, como hoje. Antes de aprovar, a proposta mostra a lista das aulas publicadas que mudam, com a razão de cada uma. A lista inclui as aulas que ficam à mesma hora mas mudam de professor. |
| F6-D34 | (G, 29 dez. 2026) Ecrã: uma faixa em **Horários**, com "Publicado até…", "Publicar até…" e "Outras datas". |

### Quem vê o quê numa semana por publicar

| Quem | O que vê |
| :--- | :--- |
| Direção | Tudo, como hoje, com a nota "Por publicar" ao lado da semana. Inclui o horário por sala |
| Professor | Nenhuma aula, cargo nem reunião, e a frase "Publicado até" com a data |
| Link das turmas | Nenhuma aula e a mesma frase |
| Link das salas livres | "O horário deste dia ainda não foi publicado." Nenhuma sala |
| Pedido direto à API, sem ser da direção | O mesmo que o ecrã. O servidor corta, não o ecrã |

Se a semana está publicada só em parte, os dias publicados mostram-se e os outros ficam vazios e assinalados.

### Como o período se junta ao que já existe

| Situação | O que acontece numa semana publicada |
| :--- | :--- |
| Janela de estabilidade | Conta a que for maior. A janela conta dias de aulas; o período conta datas |
| Falta de vários dias | Regista-se como hoje. Professores e link veem logo as substituições e os furos |
| Aulas de grupo com alunos de várias turmas | Hoje a geração nunca as tira de um dia protegido, nem quando a escola fecha. Continua assim: a proposta mostra-as na lista, com "Continua marcada num dia fechado" |
| Troca de dia (regra) | É uma decisão da direção: a geração seguinte aplica-a, e a proposta mostra as aulas que mudam |
| Mover, criar, remover e desfazer à mão | Permitidos, como hoje dentro da janela. Vê-se logo |
| Horas por colocar | A geração não as põe em dias publicados. A direção pode fazê-lo com **Criar aula** |
| Horas em dívida que só cabiam em dias publicados | Ficam em dívida, e a proposta diz quais. O resto do horário gera-se |
| Aulas a mais | Mantêm-se e aparecem nas exceções da proposta, como hoje |
| Mudança de grelha | A grelha nova começa no primeiro dia de aulas depois do período |
| Proposta por aprovar | Publicar é recusado: "Aprove ou rejeite primeiro a proposta." |
| Horário a ser gerado | Publicar é recusado até a geração acabar, para não a perder |

### Exportar (M31, M32)

| ID | Decisão |
| :--- | :--- |
| F6-D11 | (G) Ao exportar, a direção escolhe o primeiro e o último dia. Por omissão, as 4 semanas que acabam no último dia publicado; sem publicação, as próximas 4 semanas. |
| F6-D12 | (H) Exportar e publicar são ações separadas. Pode exportar-se uma semana não publicada, com aviso. |
| F6-D13 | (T) Cada exportação fica registada: quem, quando, datas, revisão e resumo criptográfico do ficheiro. O ficheiro não fica guardado. |
| F6-D35 | (G, 29 dez. 2026) Ecrã: uma página **Exportar** no menu da direção. Datas em cima, depois PDF, eSchooling e o registo. |

### PDF (M32)

| ID | Decisão |
| :--- | :--- |
| F6-D24 | (H) A4 ao alto. Página 1: até 4 grelhas semanais, umas por baixo das outras. Página 2: informação. |
| F6-D25 | (H) Página 2 da turma: professor de cada disciplina, diretor de turma, diretor de curso, feriados e pausas com nome. |
| F6-D26 | (H) Cada PDF mostra a escola, a turma ou o professor, as datas, o número da revisão e a data. |
| F6-D27 | (H) Por omissão saem dois ficheiros, um com todas as turmas e outro com todos os professores. |
| F6-D28 | (H) Em alternativa, um PDF por turma e por professor, num ZIP. |
| F6-D29 | (T) Mais de 4 semanas repetem a página 1 para cada grupo de 4. O máximo são 12 semanas. |
| F6-D30 | (T) Os cargos e as reuniões aparecem no horário do professor. O módulo previsto não aparece. |
| F6-D31 | (H) O PDF usa o nome do edifício quando a escola tem mais do que um. |
| F6-D32 | (T) O PDF lê-se bem a preto e branco. A cor nunca é a única informação. |

### eSchooling (M31)

| ID | Decisão | Espera o modelo |
| :--- | :--- | :--- |
| F6-D36 | (T) **Passar horários para o eSchooling** é uma opção da escola, em `/config`. Nasce desligada. | Não |
| F6-D15 | (H) Uma linha por hora de aula. Colunas conhecidas: data, início, 60 minutos, ano, turma, disciplina, número de processo e sala. | Não |
| F6-D16 | (H) Os valores saem dos códigos da fase 1 (M07). O da disciplina pode depender da turma. | Não |
| F6-D17 | (H) Antes de descarregar há uma verificação: aulas certas, erros que impedem e avisos. | Não |
| F6-D18 | (H) Um código em falta é um erro, com o campo para o preencher ali mesmo. | Não |
| F6-D19 | (H) O que o eSchooling não aceita por ficheiro sai à parte, numa lista para tratar à mão. | Em parte |
| F6-D20 | (T) Uma aula conjunta dá uma linha por turma. Uma substituição sai com o professor e a disciplina de quem a dá. | Confirmar |
| F6-D21 | (G) A direção vê só o que mudou desde a última passagem: substituições, aulas movidas, criadas e removidas. | Não |
| F6-D22 | (T) As mudanças saem numa lista legível, para passar à mão. Se o modelo permitir corrigir e apagar aulas, saem também em ficheiro. | Em parte |
| F6-D23 | (H) A direção marca as semanas como passadas para o eSchooling. Serve para saber o que já lá está. | Não |
| F6-D14 | (G) O ficheiro segue o modelo oficial à letra. Cabeçalhos, folhas, ordem e colunas sem uso ficam como no modelo. | **Sim** |

### Restos da fase 5

| ID | Decisão |
| :--- | :--- |
| F6-D37 | (G, 29 dez. 2026) Um botão **Criar aula** em Horários acende só as horas que aceitam uma aula, com as disciplinas que lá cabem. Sem o carregar, a grelha não mostra botões nas horas vazias. |
| F6-D38 | (T) O histórico mostra o nome da pessoa. É um defeito real, não dos dados locais: ao criar uma escola, a base de dados dá à primeira pessoa da direção o nome da escola. |
| F6-D39 | (T) Uma geração já não se perde quando nada mudou. Hoje, com várias substituições marcadas para os próximos dias, o Cronos pode deitar fora o horário acabado de fazer. |

### Fora do âmbito

Enviar os PDF por email. Publicação agendada. Ligação direta ao eSchooling. Guardar os ficheiros no servidor. Publicar só algumas turmas. Avisar os professores por email quando se publica.

## Why the Behavior Exists

O eSchooling é o sistema oficial da escola. Sem o ficheiro, cada aula teria de ser escrita lá à mão: centenas por semana.
A escola distribui hoje os horários em PDF, de 4 em 4 semanas.
Um horário que ainda pode mudar não deve chegar aos professores. Um horário que eles já têm não deve mudar sozinho.

## Components and Ownership

O inventário, medido em `08e37ee0`, está no [WBS](PHASE_6_DELIVERY_WBS.md#inventário).

### Dependências novas autorizadas

`openpyxl` já existe desde a fase 1 e escreve o ficheiro do eSchooling.
Para o PDF, `reportlab` (licença BSD). Não usar um browser no servidor: o plano atual não tem memória para isso.
O tipo de letra é o IBM Plex Sans (licença OFL), em ficheiro, com todos os acentos europeus.

## Data or Request Flow

1. A direção carrega em "Publicar até 7 de março". O Cronos mostra as datas e o que falta resolver.
2. Confirma. Professores e link público passam a ver essas semanas.
3. Em **Exportar**, descarrega os PDF. As datas já vêm preenchidas.
4. Na parte do eSchooling, preenche os códigos em falta, passa as aulas e marca as semanas como passadas.
5. Passadas 4 semanas, gera a atualização e repete. As aulas passadas já contam sozinhas (F1-D26).

## Contracts and Invariants

| ID | Invariante |
| :--- | :--- |
| F6-I01 | Com a opção ligada, só a direção recebe aulas, cargos, ocupação de salas ou propostas de um dia por publicar. O servidor aplica-o, não o ecrã. |
| F6-I02 | Uma geração nunca acrescenta uma aula a um dia publicado, salvo por troca de dia. Só tira, move ou muda de professor as aulas com uma das causas de [W07](PHASE_6_DELIVERY_WBS.md#decisões-do-plano). Cada uma aparece na proposta. |
| F6-I03 | Publicar e retirar não mudam nenhuma aula, nem acendem o aviso de horário por atualizar. |
| F6-I04 | O PDF e as linhas do eSchooling têm exatamente as aulas que a grelha mostra nessas datas. |
| F6-I05 | Duas exportações das mesmas datas, no mesmo dia e sem mudanças entre elas, dão o mesmo ficheiro e o mesmo número de revisão. |
| F6-I06 | Nenhuma linha sai com um código inventado ou vazio. |
| F6-I07 | Um conjunto de PDF sai completo ou não sai. |
| F6-I08 | Um texto que comece por `=`, `+`, `-` ou `@` sai no `.xlsx` como texto, nunca como fórmula. |
| F6-I09 | Com as opções desligadas, a geração, a visibilidade e os ecrãs de professores e alunos ficam iguais aos de hoje. |

## States and Transitions

Semana: `por publicar` -> `publicada` -> `passada`. `publicada` volta a `por publicar` só antes de começar.
Passagem para o eSchooling: `por passar` -> `passada`, marcada pela direção. Uma mudança depois disso aparece em "Mudou desde a última passagem".

## Failure Modes

| Situação | Comportamento |
| :--- | :--- |
| Sala, turma ou disciplina sem código | Erro na verificação; campo para o escrever ali |
| Aula de um professor sem número de processo | Erro, com o campo para o escrever |
| Datas sem aulas | "Não há aulas nessas datas." Nenhum ficheiro |
| Turma em FCT todo o período | A grelha diz FCT; a turma não falta no PDF |
| Horário mudou durante a exportação | Usa os dados do início e mostra esse número de revisão |
| Ninguém publicou e há sumários por escrever | O professor não os escreve até a direção publicar. O aviso do painel diz-o |
| Duas pessoas publicam ao mesmo tempo | Vale a primeira. A segunda recebe a data atual e nada muda |
| O período acabou e ninguém publicou | Professores e alunos deixam de ver aulas a partir desse dia. O painel avisa a vermelho |

## Critérios

"Quando faço X, vejo Y." Os cenários de risco `F6-R` dão a prova exata de cada um.

| ID | Quando | Vejo |
| :--- | :--- | :--- |
| C01 | Ligo **Publicar por períodos** com um horário aprovado, a uma quarta | "Publicado até" domingo dessa semana. Ninguém perde a semana em curso |
| C02 | Carrego em "Publicar até 7 de março" e confirmo, com o período a acabar a 7 de fevereiro | "Publicado até domingo, 7 de março". 2 cliques |
| C03 | Abro como professor a semana de 8 de março | 0 aulas e "Publicado até domingo, 7 de março" |
| C04 | Em "Outras datas" escolho 21 de fevereiro, com 7 de março publicado | As duas semanas de 22 de fevereiro a 7 de março deixam de se ver |
| C05 | Com 7 de março publicado, numa quarta-feira 24 de fevereiro, escolho 26 de fevereiro em "Outras datas" | Recusado: "Esta semana já começou." Domingo, 28 de fevereiro, é aceite |
| C06 | Publico 4 semanas, mudo disponibilidades noutras horas e gero | As 4 semanas iguais, aula a aula |
| C07 | Marco um professor como indisponível numa hora com 1 aula publicada e gero | A proposta mostra 1 aula em "Aulas publicadas que mudam", com a razão |
| C08 | Faltam 7 dias para o período acabar | O painel mostra "O horário publicado acaba a…" e o botão "Publicar" |
| C09 | Desligo a opção | O ano inteiro visível, como hoje, depois de confirmar |
| C10 | Descarrego os PDF de 36 turmas e 65 professores, 4 semanas | 2 ficheiros, com 72 e 130 páginas |
| C11 | Abro um PDF de uma escola com disciplinas de 60 letras | Nenhum nome cortado nem sobreposto |
| C12 | Abro **Exportar** no eSchooling com 1 sala sem código, usada em 3 aulas | "3 aulas têm um código em falta" e 1 campo. Preenchido, 0 |
| C13 | Marco 4 semanas como passadas. Movo 1 aula de Português, crio 1 de Inglês e removo 1 de Matemática, todas de 1 hora e em horas diferentes | "Mudou desde a última passagem: 3 horas", com o antes e o depois de cada uma |
| C14 | Abro Horários num feriado | Nenhum botão de criar aula nesse dia |
| C15 | Carrego em **Criar aula** numa semana com 2 horas possíveis | 2 horas acesas, com o nome das disciplinas; as outras dizem a razão ao tocar |
| C16 | Carrego em **Criar aula** numa semana sem horas possíveis | "Nenhuma hora desta semana aceita uma aula", e o modo continua ao mudar de semana |
| C17 | Mudo uma aula à mão e abro o histórico | O meu nome, nunca o da escola |
| C18 | Marco 20 substituições para as próximas semanas e gero | Uma proposta para aprovar, nunca "os dados mudaram" |
| C19 | O período acabou ontem | O painel mostra a vermelho "Os professores e os alunos não veem aulas desde…" |
| C20 | Abro "Publicar até…" com 3 faltas por decidir nessas semanas e 12 horas por colocar no ano | Os dois números, 3 e 12, e o botão "Publicar" ativo |
| C21 | Exporto uma semana por publicar | O aviso "Estas semanas ainda não estão publicadas" e os ficheiros |
| C22 | Escolho "um PDF para cada" com 36 turmas e 65 professores | 1 ZIP com 101 ficheiros, cada um com o nome da turma ou do professor |

## Cenários de risco

| ID | Perigo | Cenário | Resultado exato |
| :--- | :--- | :--- | :--- |
| F6-R01 | Visibilidade | Professor pede pela API uma semana não publicada | Lista vazia e a data do fim do período; a direção vê as aulas |
| F6-R02 | Opção desligada | Escola atual | Tudo visível, como hoje |
| F6-R03 | Proteção | Publicar 4 semanas, mudar disponibilidades que não tocam numa aula publicada, gerar | As 4 semanas iguais, aula a aula |
| F6-R04 | Proteção e janela | Janela de 14 dias de aulas e período de 4 semanas (20 dias de aulas) | 20 dias protegidos. Com a janela a 25, 25 dias |
| F6-R05 | Ecrã antigo | Pedir à API uma publicação com um "último dia publicado" que já não é o atual | `409`, com o dia certo; nada muda |
| F6-R06 | Falta no período | Substituição numa semana publicada | O professor e o link veem-na logo |
| F6-R07 | Conta certa | Verificar 4 semanas de uma turma | Linhas = horas na grelha; conjuntas uma por turma |
| F6-R08 | Código em falta | Uma sala sem código | Verificação com 1 erro; passar bloqueado |
| F6-R09 | Só mudanças | O caso de C13 | Exatamente 3 mudanças: 1 movida, 1 criada, 1 removida |
| F6-R10 | Modelo | Comparar o ficheiro com o modelo oficial | Folhas, 2 linhas de cabeçalho e 13 colunas iguais. **Espera A01** |
| F6-R11 | Hora de verão | Período que atravessa 28 de março | A hora local mantém-se |
| F6-R12 | Semana partida | Período que acaba à quarta | Quinta e sexta vazias e assinaladas para professores e link |
| F6-R13 | Feriado | Semana com feriado | O nome do feriado na grelha e na página 2 |
| F6-R14 | Tamanho | PDF de 36 turmas e 65 professores, 4 semanas | 202 páginas; até 10 s; até 50 MB a mais na API |
| F6-R15 | Texto comprido | Disciplina com 60 caracteres numa aula de 1 hora | Sem texto cortado nem sobreposto |
| F6-R16 | Fórmula | Turma chamada `=1+1` | Texto no ficheiro. **Espera A01** |
| F6-R17 | Isolamento | Exportar com o identificador de outra escola | `404` |
| F6-R18 | Códigos | Verificar com turmas, disciplinas, salas e professores importados da DSD | Cada linha sai com os códigos guardados na importação |

Os riscos `F6-R19` em diante estão no [WBS](PHASE_6_DELIVERY_WBS.md#riscos-novos).

## O que pedir à escola

A pergunta A01 fica respondida com estes pontos. Só a funcionalidade 7 espera por eles.

1. O ficheiro modelo de importação de aulas, tirado do eSchooling **da própria escola**, vazio e sem alterações.
2. Um ficheiro já preenchido que o eSchooling tenha aceitado. Pode ter nomes inventados.
3. O que acontece ao importar outra vez a mesma semana: atualiza, repete ou recusa? Como se apaga uma aula?
4. Como entram uma substituição, uma aula conjunta de duas turmas e um grupo com alunos de várias turmas.
5. O que significam as colunas que hoje ficam com o valor do modelo, e se uma aula pode ter menos de 60 minutos.
6. A lista dos códigos de turmas, disciplinas e salas, como o eSchooling os mostra.
7. Uma pessoa e uma hora para fazer uma importação verdadeira de uma semana. É a única prova que conta.

## Verification Procedure

Além da [aceitação comum](README.md#aceitação-de-cada-fase):

1. Publicar 4 semanas da escola piloto. Gerar uma atualização com mudanças e comparar as 4 semanas, aula a aula.
2. Exportar os PDF e abrir 3 turmas e 3 professores, no ecrã e impressos a preto e branco.
3. Com o modelo, exportar o período e pedir à escola que o importe no eSchooling.
4. Confirmar o ensaio 5 de HO-03.
5. Fazer um ciclo completo: decidir as faltas, gerar, publicar, exportar. Medir o tempo da direção.

A fase pode fechar sem a funcionalidade 7, com A01 registada como aberta. O [fecho do programa](README.md#fecho-do-programa) espera por ela.

## Coexistência

A decisão D06 do horário público, "qualquer semana do ano letivo", muda quando a opção está ligada. Atualizar esse spec.
O aviso dos 28 dias sem gerar (D25 do motor) mantém-se e combina com o ciclo de 4 semanas.

## Passagem (29 dez. 2026)

As funcionalidades **0, 1, 2, 3, 4, 5 e 6** e o fecho **8** estão em produção. A funcionalidade **7** (ficheiro oficial `.xlsx` do eSchooling) fica **aberta e bloqueada** pela pergunta `A01` até a escola entregar o modelo oficial.

| Func. | Entrega | Pull request | Merge |
| :--- | :--- | ---: | :--- |
| 0 | Ordem determinística das reservas no snapshot (`C18`, `W25`) | #414 | `717f4a83` |
| 2 | Criar aula só onde dá (`C14–C16`, `W02`) | #415 | `2e9e7979` |
| 1 | Nome da pessoa no bootstrap do fundador (`C17`, `W01`, `0029_bootstrap_display_name`) | #416 | `4e4a5ffe` |
| 3 | Publicar por períodos (`C01–C05, C09, C20`, `W03–W06, W09–W11, W23`, `0030_schedule_publication`) | #418 | `15427c9d` |
| 5 | PDFs de horários, `schedule_export` e página **Exportar** (`C10, C11, C21, C22`, `W12–W17`, `0031_schedule_export`) | #419 | `9f440d03` |
| 4 | Proteger semanas publicadas, `W07`, `W22`, avisos e base da aceitação local (`C06–C08, C19`, `W07, W08, W22`) | #420 | `2bb56489` |
| 6 | Preparar o eSchooling, códigos em falta e passagem (`C12, C13`, `W18–W21`, `0032_eschooling_option`) | #421 | `732b5f89` |
| 8 | Correção do script `--phase 6`, leitura otimizada dos PDFs/eSchooling, guias, glossário e passagem | — | este PR |

**Desvios:**

- A migração de `W01` (`0029_bootstrap_display_name`) confirmou em produção `display_name_equals_org=1 / w01_fixable=0` antes e depois (sem nomes).
- O CI passou a ignorar temporariamente `CVE-2026-137940` em `.github/workflows/ci.yml` com aprovação do dono (#419).
- `scripts/test-plan.mjs` acrescentou `eschooling_service.py` e `eschooling.py` à área `horarios` com aprovação do dono (#421).
- `school_acceptance_phase6.py` comparava aulas entre versões por `lesson_id` (chave primária que muda em cada versão); foi corrigido para comparar por `(stable_key, assignment_id)`.
- A primeira medição real dos dois PDFs deu `10,75 s` (acima do limite de `10,0 s`). Foram eliminadas leituras repetidas em `export_service.py` (intervalo único via `operations.week_schedule(..., date_to=...)`, sem cargos no PDF de turmas, e reutilização das aulas já lidas em `role_service.teachers_role_week`) e em `eschooling_service.py`. No benchmark sintético à mesma escala (36 turmas, 2 edifícios, 50 professores, 3 960 aulas em 4 semanas), o par de PDFs desceu de `10,75 s` para `4,36 s` (`1,93 s` turmas + `2,43 s` professores) e a verificação do eSchooling de `2,05 s` para `1,37 s`.
- O tutorial (`/guide`) mantém-se fixo nos 13 passos em ambiente de demonstração porque as duas opções novas nascem desligadas.

**Riscos abertos:**

- Funcionalidade **7** (ficheiro oficial `.xlsx` do eSchooling) bloqueada até chegar o modelo oficial (`A01`). A importação real de uma semana pela escola só se prova nessa entrega.
- O aviso `CVE-2026-137940` está ignorado temporariamente na CI e deve ser revisto quando sair correção do pacote.
- No ecrã do eSchooling, uma substituição sem sala aparece sem campo de código editável (*"Sem registo associado para guardar código aqui."*), como esperado.

**Medições** (29 dez. 2026, aceitação local `--phase 6`, dados reais, base descartável, mesmas datas das fases 4 e 5: início 4 jan., preferencial 2 jul., limite 30 jul.):

| O que se mediu | Resultado | Limite / referência |
| :--- | ---: | :--- |
| Diferenças nas 4 semanas publicadas (3 944 aulas) | **0** (`unexplained_changes: []`) | 0 não explicadas |
| Violações das regras (`F3-I01` a `F3-I06`) | **0** nas rondas 1 e 2 | 0 |
| Aulas colocadas, ronda 1 | 20 117 | 20 117 na fase 5 |
| Horas por colocar, ronda 2 | **2 941 h** | 3 168 h na fase 5 (**−227 h**) |
| Publicar 4 semanas (3 944 aulas) | **0,134 s** | 2,0 s |
| Verificar eSchooling (3 944 linhas, 33 entidades sem código, 24 itens manuais) | **2,046 s** (antes) → **1,368 s** (bench 3 960 aulas otimizado) | 5,0 s |
| Exportar os dois PDFs (turmas + professores) | 10,75 s (antes) → **4,364 s** (bench 3 960 aulas: 1,93 s + 2,43 s) | 10,0 s |
| Memória extra dos PDFs | **0,0 MiB** | +50 MiB |
| Gerar, rondas 1 e 2 (portátil a ~55% de CPU de fundo) | 797 e 596 s | 693 e 413 s na fase 5 (sem mudança de código no motor) |
| Aprovar, rondas 1 e 2 | 9,7 e 52,1 s | 7 e 34 s na fase 5 |
| Pico de memória (sem / com PDF no mesmo processo) | 671 / 719 MiB | 696 MiB na fase 5 |

**Investigação dos tempos de geração:** entre `08e37ee0` (fecho da fase 5) e `732b5f89` (PR #421), nenhum ficheiro do motor de pesquisa (`constructive.py`, `solver.py`, `candidate_validation.py`) foi alterado. Na ronda 1 (**Publicar por períodos** desligado, zero semanas publicadas) o resultado manteve-se igual (`20 117` aulas) com a mesma variação proporcional causada pela carga de fundo de CPU no portátil (4 núcleos a ~55%).

## Source Map

- `backend/app/scheduler/infrastructure/snapshot.py`, `operations.py`, `substitute_facts.py`, `manual_edit.py`
- `backend/app/services/schedule_service.py`, `public_timetable_service.py`, `free_rooms_service.py`, `settings_service.py`
- `frontend/src/pages/Schedules.jsx`, `MySchedules.jsx`, `PublicTimetable.jsx`, `FreeRooms.jsx`

## Related Documents

- [WBS da fase 6](PHASE_6_DELIVERY_WBS.md)
- [Fase 5 — Dia a dia da direção](PHASE_5_DAILY_OPERATIONS.md)
- [Programa](README.md)
