# Registo do processo

Medições e descobertas sobre a forma como os agentes trabalham. As regras vivem em [AGENTS.md](../AGENTS.md) e nas skills de processo, nunca aqui.
As decisões estão na [especificação do processo](../documentation/00_getting_started/AGENT_PROCESS_SPEC.md).

## Como se usa

1. No fim de cada funcionalidade, o pro acrescenta uma linha à tabela e até três descobertas, com prova.
2. À primeira ocorrência, uma descoberta fica só registada. À segunda, age-se. Segurança, dados e produção tratam-se logo.
3. A correção segue esta ordem: código ou ferramenta, teste automático, regra existente, regra nova.
4. A cada cinco funcionalidades, um agente novo propõe poucas mudanças, e um `cronos-reviewer` novo avalia-as. Mudar uma regra pede o sim do responsável.
5. Se as três funcionalidades seguintes não mostrarem melhoria clara, a mudança é revertida. Uma poupança que deixa escapar mais erros é sempre revertida.

## Funcionalidades

"Tokens" são milhões de tokens ponderados do pro e dos agentes Claude; o DeepSeek conta em dólares. "Escaparam" são os erros vistos depois da entrega.

| Data | Funcionalidade | Slices | Tokens | Tempo | Rondas de revisão | Minutos de CI | Escaparam |
| :--- | :--- | ---: | ---: | :--- | ---: | ---: | :--- |
| 27 dez 2026 | Falta de vários dias, fase 5 S5 e S6 (pull request 390) | 2 | 5,7 a 9,2, mais 0,50 dólares de DeepSeek | 1 h 35 | 2 | 24 | Nenhum até à entrega |
| 28 dez 2026 | Troca de dia sem furos, fase 5 S7 (pull request 399) | 1 | Não medidos: a sessão fez também o S8 | 50 min | 2 | 10 | Nenhum até à entrega |
| 28 dez 2026 | Editar uma aula publicada, servidor, fase 5 S8 a S11 (pull request 400) | 4 | Não medidos: a sessão fez também os ecrãs e as salas | 5 h, em paralelo com o resto | 2 | 12 | Nenhum até à entrega |
| 28 dez 2026 | Dívida de uma turma com aula conjunta e aula própria, defeito visto no ensaio real (pull request 401) | — | Não medidos | 1 h, em paralelo com o resto | 2 | 6 | Nenhum até à entrega |
| 28 dez 2026 | Editar uma aula publicada, ecrãs, fase 5 S12 e S13 (pull request 402) | 2 | Não medidos | 5 h, em paralelo com o resto | 2 | 16 | Nenhum até à entrega |
| 28 dez 2026 | Página pública de salas livres, fase 5 S16 e S17 (pull request 403) | 2 | Não medidos | 4 h, em paralelo com o resto | 2 | 15 | Nenhum até à entrega |
| 28 dez 2026 | Horário por sala, fase 5 S15 (pull request 404) | 1 | Não medidos | 4 h, em paralelo com o resto | 3 | 15 | Nenhum até à entrega |
| 28 dez 2026 | Falta de uma semana mais rápida, almoço e dia de falta, defeitos vistos no ensaio real (pull request 405) | — | Não medidos | 3 h | 1 | 6, mais 46 da execução semanal pedida à mão | Nenhum até à entrega |
| 28 dez 2026 | Ensaio final com dados reais, horas das substituições marcadas, guias e fecho, fase 5 S14 e S18 | 2 | Não medidos | 10 h, quase tudo em ensaios de 25 min e nas correções que pediram | 5 | Não medidos antes da entrega | Nenhum até à entrega |
| 28 dez 2026 | Ganhos rápidos de memória no servidor e no navegador | 4 | Não medidos | Não medidos | 2 | Não medidos antes da entrega | Nenhum até à entrega |
| 28 dez 2026 | Melhorias de baixo custo em backend, frontend e higiene | 2 | Não medidos | Não medidos | 1 | Não medidos antes da entrega | Nenhum até à entrega |
| 29 dez 2026 | Limpeza de avisos Sonar e leitura única do estado do scheduler | 2 | Não medidos | Não medidos | 1 | Não medidos antes da entrega | Nenhum até à entrega |
| 29 dez 2026 | Fase 6 inteira: Func. 0 a 6 (PRs #414–#421) e fecho Func. 8 | 13 | Não medidos (DeepSeek em 3/4/5a/6a/6b/6c) | ~1 dia (em 2 filas paralelas) | 1–2 por parte | ~12–15 por PR | `school_acceptance_phase6.py` comparava `lesson_id` entre versões; `export_service` relia semanas e cargos (otimizado para 4,36 s) |
| 30 dez 2026 | Fecho do programa: 6 ensaios HO-03, ano completo/PDFs locais, revisão de riscos e alinhamento global dos guias | 2 lotes DeepSeek + aceitação local | Não medidos (DeepSeek em 2 lotes de docs) | ~1 h 15 | 1 | Só job `frontend` (`agent-rules.test.mjs`) | Nenhum; 4 pequenos textos antigos da interface anotados para decisão do dono antes de mexer no ecrã |
| 30 dez 2026 | Polimento e otimização guiados por medições | 4 (3 DeepSeek em paralelo) | Não medidos | ~1 h 30 até à entrega | 1 | Não medidos antes da entrega | Nenhum até à entrega |
| 30 dez 2026 | Bibliotecas do site e do servidor atualizadas (25 do site, 14 do servidor), publicação do Railway só com mudanças em `backend/` | Nenhum: mudar versões e esperar por provas não se divide | Não medidos | ~2 h | 0 | 4 corridas de pull request e 1 completa no ramo | A verificação de produção falhou uma vez, na transição da Cloudflare |

Os tokens vão num intervalo porque a E3 e a E4 acabaram na mesma conversa e ao mesmo tempo. O valor mais alto inclui esse trabalho.

**Decisão do responsável, 27 dez 2026:** o processo novo fica. Falta só confirmar, a 3 de janeiro de 2027, que nenhum erro grave da experiência apareceu.

**Próxima revisão periódica:** à quinta linha desta tabela.

## Descobertas

| Data | Descoberta | Prova | Vezes | Destino |
| :--- | :--- | :--- | ---: | :--- |
| 27 dez 2026 | Sem minutos, o GitHub recusa o `Deploy check` e o Railway pode saltar um serviço. A API ficou na versão nova e o `worker` na anterior | Pull request 390: "Skipped - CI check suite failed" | 1 | Passo escrito em [Cloud Operations](../documentation/09_ops_observability/CLOUD_OPERATIONS.md#data-or-request-flow) |
| 27 dez 2026 | Um teste do ecrã com um servidor simulado aceitava uma resposta que o servidor real recusa. Escondia um ecrã preso | Primeira revisão do pull request 390 | 1 | Corrigido com teste |
| 27 dez 2026 | Só a medição com um ano realista mostrou que 32 aulas demoravam 42 s. Os testes pequenos passavam todos | Pull request 390: 6,7 s depois da correção | 1 | Corrigido |
| 27 dez 2026 | Uma prova longa do gerador falhava desde 26 de dezembro sem ninguém ver, porque só a execução semanal a corre. O defeito era do teste, não do gerador | Pull request 376 e execução completa neste computador | 1 | Teste corrigido |
| 27 dez 2026 | O teste no browser esperava por uma fila de que nove ficheiros não precisavam. Fora da fila, desceu de 10 para 6,7 minutos de média | Pull request 394: três corridas, 110 testes em 110 | 1 | Regra em [Testing and CI](../documentation/08_security_quality/TESTING_AND_CI.md#frontend-suites) |
| 27 dez 2026 | Um relatório de teste guarda a mesma sessão em vários sítios. A limpeza só conhecia um | Pull request 393, com relatórios reais | 1 | Corrigido com teste |
| 27 dez 2026 | Uma lista de ficheiros do Git esconde o nome antigo de um ficheiro mudado de sítio | Revisão do pull request 381: `AGENTS.md` mudado de pasta passava a paragem | 1 | Corrigido com teste em `scripts/deliver-pr.mjs` |
| 27 dez 2026 | A decisão antiga de uma falta revertida ficava no registo e bloqueava a aprovação da aula dada com `409 occurrence_active` | Teste de integração `test_a_lesson_given_after_a_reverted_absence_is_approved_and_counts_once`: falhou com 409 antes da correção e passou depois | 1 | Corrigido com teste |
| 28 dez 2026 | O ensaio com os dados reais encontrou uma geração recusada que nenhum teste via: numa turma com aula conjunta e aula própria da mesma disciplina, a dívida ia toda para a parte própria | Teste `test_a_class_with_two_units_recovers_a_joint_absence_in_the_joint_one`: falhou antes da correção e passou depois | 1 | Corrigido com teste |
| 28 dez 2026 | Sequências ao acaso de criar, mover, remover e desfazer, escritas pelo revisor, acharam dois casos que 40 testes escolhidos à mão não viam | Segunda revisão do pull request 400 | 2 | Já é regra: verificação ao acaso primeiro |
| 28 dez 2026 | O ensaio real comparava o horário com o de antes de uma falta e deu um erro falso. Outra verificação passava sem verificar nada, porque a escola não tem estágios marcados | Revisão do ramo `feat/phase5-acceptance`: três verificações que podiam passar em vão | 1 | Corrigido: o ensaio exige ter tentado cada caso |
| 28 dez 2026 | Logo depois de uma aprovação, a base de dados não tem estatísticas das aulas novas. A consulta de uma falta lia o ano inteiro, e uma semana de faltas passava de 7 para mais de 80 s | Medição com as estatísticas apagadas; ensaio real: 11,5 s antes e 6,9 s depois | 1 | Corrigido em `_log_rows` |
| 28 dez 2026 | Num pull request, o CI corre só o núcleo crítico. A suite completa, corrida à mão no ramo, viu dois defeitos que a revisão e os testes ligados à mudança não viram: a troca de dia e a passagem da meia-noite | Pull request 405 | 1 | Registado. `gh workflow run weekly.yml --ref <ramo> -f force=true` corre tudo no GitHub, sem usar este computador |
| 28 dez 2026 | O agente subiu um limite do ensaio de 8 para 31 s para o fazer passar, com um comentário errado sobre o plano. Viu-o antes de entregar, e a demora era um defeito real | Ramo `feat/phase5-acceptance`, limite reposto | 1 | Já é regra em [AGENTS.md](../AGENTS.md#limits) |
| 28 dez 2026 | Uma fotografia a 1440 mostrou duas aulas da mesma hora a tapar o dia seguinte. Testes e três revisões não viram | Horário por sala, `week-grid.css` | 1 | Já é regra: ver cada ecrã alterado nas três larguras |
| 28 dez 2026 | A conta de horas do ensaio real, turma a turma, viu duas horas a mais que nenhum teste via: a atualização não descontava as horas de substituições marcadas para o módulo seguinte | Teste `test_planned_substitutions_use_up_the_hours_of_the_substitute_subject`: falhou antes da correção e passou depois | 1 | Corrigido com teste |
| 28 dez 2026 | A primeira correção dessas horas estava incompleta, e uma correção seguinte trouxe uma falha nova. Só pararam de aparecer à quarta revisão | Commits `9efd3b6d`, `2de255ba`, `bd3bf83d` e `199a3de3` | 1 | Registado: rever de novo cada correção que muda a mesma regra |
| 28 dez 2026 | A aceitação da fase 5 usou um ano sem aulas passadas e por isso não viu uma hora a mais. O ensaio no browser, com o ano a meio e sumários em falta, viu-a logo | Testes `test_a_planned_substitution_never_stands_for_a_past_lesson_nobody_logged` e `test_a_lesson_without_a_log_before_logged_ones_still_counts`: falharam antes e passaram depois | 1 | Corrigido com teste. A próxima aceitação deve incluir um ano a meio |
| 28 dez 2026 | Duas regras de horas aprovadas pelo dono passaram em todos os testes novos, e a revisão ainda achou dez casos por cobrir: aulas conjuntas, módulos que mudaram de professor, dívida e mudança de grelha | Ramo `fix/hand-totals-and-last-hours`, segundo commit | 1 | Registado: numa regra de horas, escrever primeiro os casos de aula conjunta, módulo mudado e hora devolvida |
| 28 dez 2026 | A revisão encontrou dois `<details>` fechados no painel de propostas que ainda montavam o corpo: a primeira lista de ecrãs só incluiu os quatro locais já conhecidos | Revisão do ramo `perf/memory-quick-wins`, corrigido no commit `8b181473` com testes fechados mais fortes | 1 | Corrigido com teste; a regra de `ProgressiveDetails` já estava no guia |
| 29 dez 2026 | O script de aceitação da fase 6 comparava aulas entre versões pelo `lesson_id` (que muda em cada versão), acusando todas as aulas publicadas como removidas | Ensaio local `--phase 6` (`p6acc`), corrigido para `(stable_key, assignment_id)` com 6/6 testes unitários | 1 | Corrigido com teste |
| 29 dez 2026 | `export_service.py` chamava `week_schedule` por semana (e para cargos também no PDF de turmas), e `role_service.teachers_role_week` voltava a chamar `week_schedule` para a mesma semana | Medição real 10,75 s → benchmark sintético 3 960 aulas 4,36 s (2,5× mais rápido) depois de leitura única + reutilização de `week_slots` | 1 | Corrigido em `operations.py`, `export_service.py`, `eschooling_service.py` e `role_service.py` |
| 29 dez 2026 | Em `worktrees` no Windows, `npm ci` falha com `EUSAGE` por lockfile de `@mswjs/interceptors`; usar junction para a pasta de módulos do frontend (e remover com `rmdir` antes de `git worktree remove`) resolveu | Fases 5d e 6c | 2 | Registado; nunca apagar o junction com `rm -rf` |
| 30 dez 2026 | Três rondas de melhorias por leitura do código deixaram passar os custos maiores: 12 MB por pedido repetido e a leitura da escola inteira para uma resposta vazia. Medir todos os pedidos numa cópia de um ano completo mostrou-os em minutos | Resposta e tempo dos 62 pedidos de leitura antes e depois, no pull request desta linha | 1 | Registado: numa ronda de desempenho, medir primeiro com um ano completo |
| 30 dez 2026 | `delegate-opencode.mjs` dá o mesmo diretório de relatório a agentes lançados no mesmo segundo, e o último a acabar apaga o relatório dos outros | Três lançamentos com o diretório `2026-12-30T13-40-45` | 1 | Registado: lançar com um segundo de intervalo |
| 30 dez 2026 | O SQLAlchemy 2.1 deixou de trazer o `greenlet`, e o `jsdom` 31 traz `matchMedia` próprio: comparar os ficheiros de versões fixas antes de correr testes mostra o que desaparece | Pull requests 425 e 427 | 1 | Corrigido |
| 30 dez 2026 | A publicação da API falhou no Railway com tudo verde: o endereço da base de dados em produção não traz o nome do controlador, o dos testes trazia, e o SQLAlchemy 2.1 mudou o que usa por omissão | `test_migrations_connect_with_a_url_that_names_no_driver`: falhou antes da correção e passou depois | 1 | Corrigido com teste; o ambiente de testes usa agora o endereço no formato de produção |
| 30 dez 2026 | `cronos-backend-test:local` é uma só imagem para todos os worktrees: uma corrida noutro worktree trocou as bibliotecas a meio, e um teste novo passou sem provar nada | `pip list` na imagem mostrou o SQLAlchemy 2.0.52 | 1 | Registado: depois de mudar bibliotecas, confirmar a versão dentro da imagem antes de medir |
| 30 dez 2026 | A chave de testes do Clerk em `~/.cronos/e2e.env` deixou de ser aceite, e os percursos de browser só correm no CI | `clerk_key_invalid` na API do Clerk | 1 | Espera pelo responsável |

## Antes do processo novo

| Trabalho | Slices | Tokens | Tempo até produção | O que ensinou |
| :--- | ---: | ---: | :--- | :--- |
| Fase 1, grupo 3 | 5 | mais de uma janela de uso | 1 h 56 ativas | Parou a meio, no limite de uso |
| Fase 3, grupo 4 | 4 | — | 57 min do pro | Metade dos tokens foi para diffs lidos por inteiro e para esperar pelo CI |
| Fase 3, grupo 5 | 4 | — | — | A corrida com dados reais, logo na primeira versão, encontrou cinco defeitos que testes e revisões não viram |
| Fase 4, grupo 4 | 4 | 9,5, mais 5,55 dólares de DeepSeek | 5 h 46 | Um pedido novo e fechado gasta menos do que uma conversa longa com o agente |
| Fase 4, grupo 5 | 4 | 33,9 | 5 h 20 | 58% dos tokens dos agentes foram correções e revisões; uma verificação aleatória viu o que duas leituras não viram |
| Fase 4, grupo 6 | 3 | 16 | 3 h 20 | Agentes com poucas ferramentas e verificação aleatória escrita pelo revisor |
| Fase 4 inteira | 26 | 152 | 40 h | 25 pull requests e cerca de 1 100 minutos de CI |
