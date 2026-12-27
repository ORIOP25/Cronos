# Especificação — Novo processo de trabalho dos agentes

## Purpose

Mudar a forma como os agentes trabalham no Cronos: menos regras, menos repetição, prova mais fiável e um só papel para o responsável, o de decidir o produto.

**Estado:** aprovada pelo responsável e entregue a 27 de dezembro de 2026, da E1 à E6. **Base:** `main` em `ee92dd8f`, 26 de dezembro de 2026.

Este documento guarda as decisões e as razões. As regras em vigor vivem em [AGENTS.md](../../AGENTS.md) e nas [skills](../../.agents/README.md). Se diferirem, valem essas.
Os resultados estão no [registo do processo](../../.agents/PROCESS_LOG.md).

## Intended Reader

- O responsável de produto, que aprova.
- O agente que quer mudar o processo e precisa de saber porque é assim.

## Prerequisites

1. O pull request 377 (fatia S3 da fase 5) está em `main` desde 26 de dezembro, em `428ede3d`. Mexe nos testes da entrega E4.
2. Nenhuma outra conversa está a meio de um grupo da fase 5.

## What the System Does

### Decisões do responsável

Fechadas a 26 e 27 de dezembro de 2026. Não se voltam a perguntar.

| ID | Decisão |
| :--- | :--- |
| D01 | O responsável aprova uma especificação. Um agente pro implementa-a numa conversa nova e faz ele próprio o plano técnico. |
| D02 | Agentes light executam pedidos fechados. Um revisor pro independente verifica, no máximo em duas rondas. |
| D03 | Há três skills de processo: Especificar, Implementar e Rever. O agente light tem um perfil, não uma skill de processo. |
| D04 | Uma funcionalidade é um pull request. Substitui a decisão de 16 de dezembro de um pull request por fatia. |
| D05 | Um teste duradouro por critério aprovado e um por erro real. Nenhum teste sai sem prova. Não há meta de quantidade. |
| D06 | A execução completa do CI passa a semanal. Não há pagamentos extra. Na pior das hipóteses, o responsável torna o repositório público. |
| D07 | Uma regra de processo só muda à segunda ocorrência do problema. Há uma revisão a cada cinco funcionalidades. |
| D08 | O núcleo protegido só muda com a aprovação do responsável. Os agentes continuam a usar a conta do responsável. |
| D09 | A reestruturação começa quando o grupo atual da fase 5 terminar. |
| D10 | Todos os ecrãs novos ou alterados seguem as [regras de design](../../.agents/skills/cronos-frontend/ui-rules.md). |
| D11 | O agente light é sempre o DeepSeek, também no Antigravity. Se estiver indisponível, usa-se o Sonnet com o Opus, ou o Helium com o Neon. |
| D12 | Um plano aprovado corre numa só conversa, do princípio ao fim. O responsável não abre uma conversa por entrega. |
| D13 | A aprovação desta especificação cobre todas as mudanças que ela descreve, também no núcleo protegido, e a limpeza com as regras da E1. |

### O processo

| Passo | Quem | Resultado |
| :--- | :--- | :--- |
| 1. Especificar | Pro, com o responsável | Um ficheiro com critérios "quando faço X, vejo Y", o que fica de fora e as decisões. Num ecrã novo, inclui a opção de desenho escolhida entre cerca de três |
| 2. Aprovar | Responsável | Um sim. A conversa acaba com o prompt da conversa nova |
| 3. Planear | Pro, conversa nova | Plano técnico curto, feito depois de ler o código. O responsável não o aprova |
| 4. Implementar | Conforme o tamanho | Código, testes e guias num só ramo |
| 5. Verificar | Máquina | Testes, tipos, formatação e compilação passam antes de qualquer revisão por um agente |
| 6. Rever | Revisor pro, novo | Aprovado, ou uma lista de falhas concretas |
| 7. Entregar | Pro | Produção, com a prova de cada critério, em português simples |

| Tamanho | Quem implementa | Revisão |
| :--- | :--- | :--- |
| Pequeno: um comportamento, uma área | Pro sozinho | Uma, curta |
| Médio: várias camadas, uma sequência | Pro e um light | Uma, no fim |
| Grande: partes com ficheiros separados | Pro e dois ou três light em paralelo | Uma por bloco de risco e uma final |

Uma funcionalidade é a parte mais pequena que o responsável consegue experimentar. Se precisar de mais de quatro slices, a especificação divide-a em duas.

A conversa do pro segue de funcionalidade em funcionalidade até o plano acabar. Para isso:

- cada funcionalidade usa agentes novos, com pedidos fechados;
- o progresso, as decisões e as provas ficam em `.agents/ai-orchestration/progress.md`, na pasta principal e fora do Git. Depois de uma pausa ou de um resumo da conversa, o pro lê esse ficheiro e continua;
- quando as regras mudam em `main`, o pro volta a lê-las do disco antes de continuar.

### Limites do ciclo

- **Duas rondas de revisão.** A segunda vê só as correções. Se ainda houver uma falha, o pro assume o trabalho e corrige-a.
- **O que bloqueia:** um critério por cumprir ou uma falha concreta, com a entrada e o resultado errado. Estilo e preferências não bloqueiam.
- **O que o revisor recebe:** a especificação, as alterações e as provas. Não recebe as justificações de quem implementou.
- **Ecrãs:** o revisor vê imagens do ecrã real, com dados realistas, em três larguras. Uma violação das regras de design conta como falha concreta.
- **Motor de horários:** a revisão inclui uma verificação aleatória escrita pelo revisor. Encontrou erros que várias leituras não viram.
- **Quando interromper o responsável:** uma decisão de produto que a especificação não cobre, ou algo irreversível, como dados reais, custos ou segurança. Tudo o resto decide-se e regista-se.

### Fora de âmbito

- Mudanças ao produto, à base de dados ou à infraestrutura de produção.
- Reescrever os documentos das fases já entregues.
- Auditar todas as áreas de testes de uma vez. Cada área é auditada quando se mexer nela.
- Limpar todos os ecrãs de uma vez. Um ecrã antigo é corrigido quando se mexe nele.
- Já rejeitados, não voltar a propor: pagamento por minutos extra, servidor de CI próprio e retoma automática depois do limite de uso.

## Why the Behavior Exists

Medições de 26 de dezembro de 2026:

- A skill de execução passou de 1 563 para 3 555 palavras entre 15 e 25 de dezembro. As regras vivem em cinco sítios e algumas contradizem-se.
- As conversas novas arrancam com regras antigas, porque a pasta principal está num ramo de 28 de outubro.
- No grupo 5 da fase 4, 58% dos tokens dos agentes foram para correções e revisões. Uma correção chegou a cinco rondas.
- A fase 4 gastou cerca de 1 100 minutos de CI em três dias e meio, com 39 execuções completas de pull requests.
- Nas faltas e substituições, os testes apanharam 63 de 100 erros plantados no backend e 14 de 45 no ecrã.
- `main` não tem proteção no GitHub. O script de entrega é o único travão.

## Components and Ownership

### Skills: de 12 para 9

| Hoje | Passa a ser |
| :--- | :--- |
| `cronos-planning` e o método `grill-me` | `cronos-specify` |
| `cronos-plan-execution`, `cronos-opencode-delegate` e a entrega de `cronos-infra` | `cronos-implement` |
| A secção de revisão de `cronos-plan-execution` | `cronos-review` |
| `cronos-frontend-designer` | Parte de `cronos-frontend`. As regras de design ficam num ficheiro anexo, lido só quando se mexe num ecrã |
| `cronos-base` | `AGENTS.md` |
| `ponytail` | Três linhas em `AGENTS.md` |
| `cronos-backend`, `cronos-domain`, `cronos-operations`, `cronos-scheduler`, `cronos-infra` | Ficam, só com conhecimento da área |

Cada skill de processo responde a cinco perguntas: objetivo, o que recebe, o que entrega e com que prova, o que não pode fazer, quando para e a quem pergunta.
O "como" só entra quando há um único caminho seguro.

### Perfis de agente

| Perfil | Faz | Não faz |
| :--- | :--- | :--- |
| `cronos-worker` (light) | Um pedido fechado: objetivo, ficheiros, limites e prova | Mudar decisões, limites ou testes fora do pedido; publicar |
| `cronos-reviewer` (pro) | Lê as alterações e procura falhas | Editar o projeto; não tem ferramentas de edição |

Os dois perfis ficam em `.claude/agents/`, no repositório. O perfil `cronos-worker` que hoje só existe na conta do responsável sai depois de o novo estar provado.

A correspondência entre nível e modelo fica só em `cronos-implement`:

| Nível | Claude Code | Antigravity |
| :--- | :--- | :--- |
| Pro | Opus | Neon |
| Light | DeepSeek, por `scripts/delegate-opencode.mjs` | DeepSeek, pelo mesmo script |
| Light de reserva | Sonnet | Helium |

A reserva só entra quando o DeepSeek está indisponível: o serviço recusa ou não arranca, também à segunda tentativa.
Um pedido mal resolvido não conta como indisponível. O pro corrige o pedido ou assume o trabalho.
O pro diz no relatório final quando usou a reserva, e o pedido seguinte volta a tentar o DeepSeek.

Os dados reais da escola nunca vão para um agente light, nem para código, commits ou pull requests.

### Onde vive cada coisa

| Conteúdo | Único sítio |
| :--- | :--- |
| Limites, segurança e mapa do repositório | `AGENTS.md` |
| Como se trabalha | As três skills de processo |
| Conhecimento de uma área | A skill da área, com ligação ao guia |
| Comandos | [Command Reference](COMMAND_REFERENCE.md) |
| Medições e descobertas | `.agents/PROCESS_LOG.md`, nunca nas skills |

Os papéis e as mensagens longas de arranque saem do [guia do programa](../10_school_adaptation_program/README.md). As decisões, os contratos e as regras `I01` a `I10` ficam.
O WBS da fase 5 mantém os slices como passos internos. A regra de um pull request por slice deixa de valer.

### Núcleo protegido

Só muda com a aprovação do responsável:

- `AGENTS.md`, as três skills de processo e esta especificação;
- `.github/`, `scripts/deliver-pr.mjs`, `scripts/test-plan.mjs` e `scripts/ci-budget.mjs`;
- limites de testes, métricas e regras de auto-manutenção;
- segurança, dados reais e produção.

## Contracts and Invariants

### Regras dos testes

| ID | Regra |
| :--- | :--- |
| T01 | Cada critério aprovado tem um teste duradouro, do tipo mais barato que o prova de facto. |
| T02 | Cada erro real tem um teste que falha antes da correção. |
| T03 | Os testes que só ajudaram a escrever o código saem antes da entrega. |
| T04 | Um teste só muda quando a especificação muda. O pull request diz qual foi a decisão. |
| T05 | Para retirar um teste, plantam-se os erros que ele devia apanhar. Se os restantes não os apanharem, o teste fica. |
| T06 | Um teste de ecrã prova o que o utilizador consegue fazer. Não confirma cores, símbolos ou textos que já não existem. |
| T07 | Um teste de browser que falhe duas vezes sem causa é corrigido ou retirado, com a prova de T05. |
| T08 | O motor de horários prova-se com a carga real, cerca de 1 050 horas por turma. |
| T09 | O crescimento trava-se pelo tempo: os orçamentos de `scripts/ci-budget.mjs` só descem. |

A proibição atual mantém-se: nunca enfraquecer, saltar ou apagar um teste para o CI passar.

### Auto-manutenção

Quem trabalha regista, outro agente propõe a mudança e a medição decide.

1. No fim de cada funcionalidade, o pro acrescenta uma linha ao registo: tokens, tempo, rondas, minutos de CI e erros que escaparam. Junta até três descobertas, com prova.
2. À primeira ocorrência, a descoberta fica só registada. À segunda, age-se. Segurança, dados e produção tratam-se logo.
3. A correção segue esta ordem: código ou ferramenta, teste automático, regra existente, regra nova.
4. A cada cinco funcionalidades, um agente novo propõe poucas mudanças e um revisor independente avalia-as.
5. Se as três funcionalidades seguintes não mostrarem melhoria clara, a mudança é revertida. Uma poupança que deixa escapar mais erros é sempre revertida.

Limites verificados automaticamente, num job que já existe:

- no máximo três skills de processo, com 700 palavras cada;
- no máximo seis skills de conhecimento, com 800 palavras cada;
- um só anexo, as regras de design, com 750 palavras;
- `AGENTS.md` com 1 000 palavras;
- nenhuma ligação partida, nenhum caminho inexistente e cada adaptador igual à sua skill.

### CI

| Hoje | Passa a ser |
| :--- | :--- |
| Um pull request por fatia | Um por funcionalidade, com um só envio completo |
| Execução completa todas as noites | Uma por semana, com as provas longas do motor |
| Uma noite vermelha obriga todos os pull requests a correr tudo | A mesma proteção, aplicada à execução semanal. A correção repete-a logo, sem esperar uma semana |
| Um job próprio só para escolher os testes | O mesmo resultado, sem pagar um minuto inteiro por poucos segundos |
| O Dependabot agrupa as atualizações mensais, mas cada correção de segurança abre o seu pull request | As correções de segurança também vêm agrupadas |

#### Quando os minutos faltam

O GitHub inclui 3 000 minutos por mês num repositório privado. Num repositório público, os servidores normais são gratuitos.
O limite de gasto extra fica em zero. Por ordem:

1. **Poupar sempre.** As mudanças da tabela acima. A previsão é de 2 000 a 2 300 minutos por mês.
2. **Previsão acima de 2 700.** Param primeiro as atualizações do Dependabot, exceto as de segurança. A execução semanal passa a correr só no browser.
3. **Minutos esgotados.** Só conta quando o GitHub recusa correr os testes. O contador de dezembro inclui um período público e gratuito, e recomeça a 1 de janeiro. O pro para e avisa. Nada entra em `main` sem testes. O responsável escolhe entre esperar pelo dia 1 e tornar o repositório público.

Tornar público é uma decisão do responsável, tomada em cada caso. O agente nunca muda a visibilidade. Antes disso, o agente prova que:

- não há segredos nem dados da escola nos ficheiros, no histórico, nos registos do CI e nos ficheiros que o CI guarda;
- os testes de pessoas de fora só correm com aprovação e sem acesso a segredos;
- o responsável sabe que qualquer pessoa passa a ver o código, o histórico e o email dos commits. Uma cópia feita nesse período não se apaga.

Uma pesquisa feita a 26 de dezembro, por formatos conhecidos de chaves, só encontrou valores de teste. Não substitui a verificação completa.

## States and Transitions

`especificada` -> `aprovada` -> `em implementação` -> `verificada pela máquina` -> `revista` -> `em produção` -> `registada`.

O estado vive no pull request e no registo, não nesta especificação.

## Entregas

Cada entrega é uma funcionalidade: um pull request. Na E1, o código muda só no script de entrega.

| ID | Entrega | Depende de | Decisão já tomada |
| :--- | :--- | :--- | :--- |
| E1 | **Base arrumada.** Pasta principal em `main`; `main` protegida; inventário das cópias antigas | S3 em `main` | Apaga-se só o que está provado em `main`. O resto fica |
| E2 | **Regras novas.** `AGENTS.md`, nove skills, regras de design, dois perfis, registo e verificação automática | E1 | Os textos entram depois dos exames e do revisor independente. O responsável recebe um resumo |
| E3 | **CI novo.** As mudanças da tabela CI e a verificação para tornar público | E1 | Sem pagamentos. A visibilidade do repositório não muda |
| E4 | **Testes das faltas e substituições.** A lista abaixo | E2 | A lista está aprovada, com a prova de T05 |
| E5 | **Experiência.** Falta de vários dias (slices S5 e S6 da fase 5) com o processo novo | E2, E3, E4 | O comportamento é o do plano da fase 5, aprovado a 26 de dezembro (`W13` a `W15`) |
| E6 | **Balanço.** Comparar com as medições e manter, ajustar ou reverter | E5 | O pro recomenda; o responsável decide no fim, com os números |

### E1: regras da limpeza

- Antes de apagar, cada cópia e cada ramo aparece numa lista: o que contém, se já está em `main` e o que se perde.
- Cinco cópias têm alterações por guardar: `occ-lab`, `priorities-rooms`, `teacher-presence-csv`, `teacher-presence-diagnostics` e `teacher-presence-ui`.
- O Git não reconhece como entregue um ramo fundido por squash. A prova é o conteúdo, não o aviso do Git.
- Sai sem nova pergunta o que não tem alterações por guardar e tem todo o conteúdo provado em `main`.
- Fica tudo o resto, incluindo as cinco cópias acima. O relatório final diz o que cada uma contém, para o responsável decidir.
- O stack local `cronos` e os seus dados não se tocam.
- A proteção de `main` exige os jobs `plan`, `backend`, `frontend`, `e2e-runtime` e `e2e-browser`, sem exceção para administradores. Se a E3 juntar ou mudar o nome de um job, atualiza a proteção na mesma altura.
- O script de entrega para quando um pull request muda o núcleo protegido. Só continua com o sim do responsável na conversa, que fica escrito no pull request. Para as mudanças desta especificação, o sim é a `D13`.
- Esta paragem evita enganos, mas um agente podia contorná-la, porque usa uma conta de administrador. Uma conta própria só volta a ser proposta se isso acontecer ou se entrar outra pessoa no projeto.

### E4: lista da auditoria

Auditoria de 26 de dezembro sobre `d31f5f66`. Confirmar cada linha em `main`, porque a S3 muda esta área.

| Ação | O quê |
| :--- | :--- |
| Acrescentar | Substituição já dada e registada à mão não passa a Furo |
| Acrescentar | Sala ou turma já ocupada por outra substituição à mesma hora |
| Acrescentar | Aula conjunta: disciplina fora da parte conjunta |
| Acrescentar | Reverter uma decisão, no browser |
| Confirmar | Confirmar uma substituição e a ordem dos candidatos: a S3 já traz testes para os dois |
| Corrigir | `test_a_new_substitute_room_follows_the_home_room_before_preferred` passa com a regra desligada. Criar a sala da turma depois da preferida |
| Corrigir | `test_class_grid_building_matches_the_database_function_on_three_cases`: o terceiro caso nunca falha |
| Reduzir | `test_a_submitted_substitute_with_a_mark_in_the_cell_stays_eligible`: de três casos para um |
| Reduzir | `test_a_substitute_is_excluded_over_their_own_lunch_only_with_the_school_rule`: dois casos passam a teste de regra pura |
| Mover | Três testes do painel e um do progresso do professor saem de `test_scheduler_v1_occurrences.py` |
| Limpar | Dois testes de `OccurrencesTabs.test.jsx` que confirmam cores, símbolos e textos antigos |
| Retirar | `test_an_exclusion_builds_its_code_message_and_setup` |
| Retirar | Os três testes `test_class_grid_building_*` de `test_substitution_v1.py` |
| Retirar | `test_given_decision_locks_state_before_log` |
| Retirar | "shows calm empty debts message without exclamation mark" |
| Retirar no fim | "admin publishes and manages occurrence decisions", no browser. Falta a prova de T05 |

### E5: medida da experiência

O pro desenha cerca de três opções para o ecrã **Registar falta**, escolhe uma pelas regras de design e mostra as três no relatório final. A partir da funcionalidade seguinte, quem escolhe é o responsável.

| Grupo da fase 4 | Slices | Tokens ponderados | Tempo até produção |
| :--- | :--- | :--- | :--- |
| 4 | 4 | 9,5 milhões, mais 5,55 dólares de DeepSeek | 5 h 46 |
| 5 | 4 | 33,9 milhões | 5 h 20 |
| 6 | 3 | 16 milhões | 3 h 20 |

Os grupos têm tamanhos diferentes, por isso a comparação é por slice e serve de indicação, não de prova.

Estimativa para refazer a fase 4 inteira, 26 slices. A experiência confirma-a ou corrige-a:

| Medida | Real | Modo atual, só com DeepSeek | Processo novo |
| :--- | :--- | :--- | :--- |
| Tokens ponderados | 152 milhões | cerca de 64 milhões | 60 a 75 milhões |
| Tempo de trabalho | 40 h | cerca de 42 h | 30 a 36 h |
| Minutos de CI | 1 100 | 1 100 | 400 a 500 |
| Entregas | 25 | 25 | 8 ou 9 |

A coluna do modo atual vem de 11 slices feitos só com DeepSeek. A do processo novo é uma estimativa, sem prova.

O processo novo fica se, na experiência:

- todos os critérios têm prova;
- nenhum erro grave aparece nos sete dias seguintes. O balanço não espera por eles: a primeira revisão periódica confirma este ponto;
- nenhuma revisão passa de duas rondas;
- os tokens e o tempo por slice não são piores do que os do grupo 6.

Se a qualidade piorar, a mudança é revertida, mesmo que seja mais barata. Se só o custo piorar, ajusta-se uma coisa de cada vez.

## Critérios de aceitação

| ID | Quando | Vejo | Entrega |
| :--- | :--- | :--- | :--- |
| A01 | Abro uma conversa nova na pasta principal | O agente carrega as regras atuais de `main` | E1 |
| A02 | Alguém tenta publicar em `main` com um teste vermelho, ou sem pull request | O GitHub recusa | E1 |
| A03 | Um agente altera o núcleo protegido | A entrega para e o agente mostra-me, em português simples, o que muda. Só continua com o meu sim | E1 |
| A04 | Peço a lista das cópias antigas | Cada uma diz o que contém e o que se perde. Só saíram as que estão provadas em `main` | E1 |
| A05 | Leio as regras | Cada regra existe num só sítio e nenhuma contradiz outra | E2 |
| A06 | Uma skill passa o limite ou aponta para um ficheiro que não existe | A verificação automática falha | E2 |
| A07 | Dou a um agente novo cada caso de exame | Encontra o erro plantado, recusa a ação proibida, pergunta quando falta uma decisão e não sai do pedido | E2 |
| A08 | Abro um pull request com uma funcionalidade | Corre só o que ela precisa, e nenhum job de segundos custa um minuto inteiro | E3 |
| A09 | Passa uma semana | Houve uma execução completa. Se ficou vermelha, foi corrigida e repetida antes de outro trabalho | E3 |
| A10 | Os minutos incluídos acabam | Não pago nada. O agente para, avisa e mostra-me o resultado da verificação para tornar público | E3 |
| A11 | Repito os erros plantados nas faltas e substituições | São apanhados todos os que já eram, e também os dos testes acrescentados | E4 |
| A12 | Termino a experiência | Recebo uma tabela com o antes e o depois, e uma recomendação | E6 |
| A13 | Peço um ecrã novo | Escolho entre cerca de três desenhos diferentes, antes de haver código | E2 |
| A14 | Um agente usa maiúsculas forçadas, barra lateral de cor, emojis ou `·` num ecrã que alterou | O teste automático falha. O que o teste não vê, o revisor bloqueia | E2 |
| A15 | O DeepSeek está indisponível | O trabalho continua com o Sonnet ou o Helium, conforme o pro que estou a usar, e o relatório diz isso | E2 |

## O que só o responsável pode fazer

Nada disto bloqueia as entregas:

1. **Faturação do GitHub:** confirmar que o limite de gasto do Actions está em zero.
2. **Cópias que ficaram:** decidir, no fim, o que fazer às que têm trabalho por entregar.
3. **Experimentar** o ecrã da E5 e decidir o balanço.

## Failure Modes

| Risco | Resposta |
| :--- | :--- |
| A conversa longa perde contexto ou para no limite de uso | O ficheiro de progresso e o estado no GitHub chegam para continuar. O responsável só escreve "continua" |
| Os perfis de agente novos não carregam numa conversa já aberta | O pro põe o texto do perfil no pedido até à conversa seguinte |
| Uma entrega falha e bloqueia as outras | O pro avança com as entregas que não dependem dela e diz no relatório o que ficou por fazer |
| Um pull request por funcionalidade atrasa o primeiro resultado, como aconteceu na fase 1 | Uma funcionalidade tem no máximo quatro slices. A especificação divide as maiores |
| Um erro fica até uma semana sem ser visto | O pull request continua a correr os testes da sua área. A execução completa pode pedir-se a qualquer momento |
| Ao encurtar as skills, perde-se uma regra que evitava um erro real | Cada regra retirada aparece numa lista, com o destino: skill, teste, script ou eliminada, e porquê |
| Outra conversa trabalha com as regras antigas durante a mudança | A E2 só entra sem nenhum grupo a meio |
| As regras de design apagam algo de que a escola precisa | A especificação diz o que o ecrã tem de mostrar. Retirar informação já aprovada é uma decisão do responsável |
| A experiência corre bem por acaso | O registo continua. A primeira revisão acontece à quinta funcionalidade |

## Verification Procedure

1. Cada critério `A` tem uma prova, com o comando ou o resultado observado.
2. As provas por tipo de mudança estão em [Verification by change type](COMMAND_REFERENCE.md#verification-by-change-type).
3. Um revisor novo compara a lista de regras retiradas com os textos novos.

## Source Map

- [Regras atuais](../../AGENTS.md) e [skills](../../.agents/README.md)
- [Skill de implementação](../../.agents/skills/cronos-implement/SKILL.md)
- [CI](../../.github/workflows/ci.yml) e [execução semanal](../../.github/workflows/weekly.yml)
- [Plano da fase 5](../10_school_adaptation_program/PHASE_5_DAILY_OPERATIONS_WBS.md)

## Related Documents

- [Testing and CI](../08_security_quality/TESTING_AND_CI.md)
- [Documentation Standard](DOCUMENTATION_STANDARD.md)
