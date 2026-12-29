# WBS — Fase 6, Entregar

## Purpose

Decompõe [PHASE_6_DELIVERY.md](PHASE_6_DELIVERY.md) em funcionalidades e passos. As decisões `F6-D`, os invariantes `F6-I`, os critérios `C` e os riscos `F6-R01` a `F6-R18` vivem nesse documento.
Este WBS confirma a passagem da fase 5 e regista as medições que decidiram o desenho. Acrescenta as decisões `W01` a `W25` e os riscos `F6-R19` a `F6-R64`.

**Estado:** aprovada, 29 de dezembro de 2026. **Base:** `main` em `08e37ee0`, última migração `0028_free_rooms_link`.

## Intended Reader

O pro que implementa, os agentes light e o revisor.

## Prerequisites

O responsável aprovou, a 29 de dezembro de 2026, as decisões marcadas com **(vê-se)** e a correção de nomes em produção (`W01`). Ler primeiro o documento da fase.

## Passagem da fase 5

Confirmada no código em `08e37ee0`. `D/` = `backend/app/scheduler/domain/`, `I/` = `backend/app/scheduler/infrastructure/`, `S/` = `backend/app/services/`.

| Contrato | Onde está | O que falta para a fase 6 |
| :--- | :--- | :--- |
| Dias protegidos num só conjunto de datas | `I/snapshot.py` (`_stability_protected_dates`, `stability_window`), lido por todo o motor como `protected_dates` | Juntar as datas publicadas a esse conjunto. Mais nada no motor muda |
| Segunda conta dos dias protegidos | `I/substitute_facts.py` (`_booked_minutes`) repete o cálculo | Passar a usar a mesma função. O inventário antigo não o tinha |
| Aula que sai da janela | Quatro sítios: `D/capacity.py` (`is_released_from_window`), `D/candidate.py` (`hand_over_future_lessons`), e em `I/snapshot.py` `_reproject_baseline` e as aulas sem disciplina (`unresolved_identities`) | O `diff` não as mostra: saem antes de ele começar. É preciso dizer quais e porquê (`W07`) |
| Edição à mão dentro da janela | `D/manual_edit.py` (`HandEditor`) ignora os dias protegidos | Nada: já serve para semanas publicadas |
| Marcar uma proposta como desatualizada sem pedir nova geração | `record_scheduler_change(future_impacting=False)` só sobe `input_revision` | Nada (`W04`) |
| Aulas de uma semana, já com substituições e grupos | `I/operations.py` (`week_schedule`), também para a escola inteira | Deixar de fazer uma consulta por turma e dia (`W12`) |
| Códigos do eSchooling | `external_code` em `subject`, `class_subject_link`, `class` e `room`; `teacher.process_number` | Nada |
| Diretores | `class.director_teacher_id`, `course.director_teacher_id` | Nada |

`I/progress.py` e `S/teacher_service.py` estavam no inventário antigo e não entram: um já não trata da proteção, e o horizonte do professor vive em `S/schedule_service.py`.

## Medições antes de decidir

Feitas a 29 de dezembro de 2026, em bases descartáveis. O ano é o real: 36 turmas e cerca de 1 050 horas por turma.

### Mais dias protegidos

O horário foi gerado, com faltas todas as semanas desde janeiro, e atualizado a 8 de março. Uma corrida por coluna. Quatro semanas publicadas são 20 dias de aulas; publicar o período seguinte uma semana antes dá 25.

| Atualização a 8 de março | 14 dias (hoje) | 25 dias | Conclusão |
| :--- | :--- | :--- | :--- |
| Horas por colocar no ano, escola inteira | 3 143 | 3 182 | Mais 39 horas no ano, cerca de 1 por turma |
| Aulas das 4 semanas seguintes que mudaram | 0 em 1 873 | 0 em 1 873 | Sem uma causa de `W07`, nada muda |
| Furos das turmas no ano | 95 h | 83 h | Não piora |
| Turmas de uma disciplina concentrada fora de ordem | 3 | 10 | As aulas já publicadas não se mexem. Custo aceite |
| Regras de horas, almoço, salas e edifícios quebradas | 0 | 0 | Igual |
| Tempo de procura | 212 s | 236 s | Igual, dentro da variação da máquina |
| Pico de memória | 508 MiB | 507 MiB | Igual |

Das horas por colocar, 1 801 são de módulos sem professor ativo: não dependem da publicação.
Recusas: em 8 segundas-feiras, de janeiro a junho, um professor faltou a semana anterior inteira (20 casos, 397 horas perdidas). Com 14, 20, 25 e 40 dias protegidos, a leitura dos dados recusou 0 vezes. O caso que a pode provocar é raro e está em `W22`.
As corridas que contaram as horas ficaram com a leitura de `W25` ordenada por fora: sem isso, perdiam-se. Correram lado a lado; os tempos são das corridas anteriores, que se perderam só no fim.

### PDF e leituras

| O quê | Resultado | Conclusão |
| :--- | :--- | :--- |
| Desenhar 36 turmas e 65 professores, 4 semanas, 202 páginas, num só núcleo | 1,6 s; 1 MB a mais; ficheiros de 278 KB e 424 KB | Cabe na API, sem worker (`W13`) |
| O mesmo em ZIP, 101 ficheiros | 2,1 s; 3 MB a mais; 3,2 MB | Cabe na API |
| 26 semanas, dois ficheiros | 10 s; 22 MB a mais | Limite de 12 semanas (`W14`) |
| Ler as aulas das 4 semanas com `week_schedule`, escola inteira | 3 968 linhas em 4,8 s, com 4 629 consultas; 13 MB a mais | `W12` |
| Cargos de todos os professores, uma semana, com `teacher_role_week` | 6,5 s, com 5 596 consultas (92 professores) | `W12` |
| Horas possíveis para **Criar aula**, semana inteira de uma turma | 0,5 s a 0,9 s, sempre com 85 consultas (9 turmas) | `W02` |
| Turmas com alguma hora possível nessa semana | 1 em 9 | C16: dizer que não há e deixar mudar de semana |

O protótipo do PDF usou dados inventados e ficou fora do repositório.

## Decisões do plano

| ID | Decisão | Razão |
| :--- | :--- | :--- |
| W01 | Migração: `app_security.bootstrap_organization_admin` passa a guardar `requested_profile_name` como nome da pessoa. Corrige também as linhas existentes em que `organization_display_name` é igual ao nome da escola **e** a conta tem outro nome (`clerk_profile_name`, senão `name`). Sem outro nome, a linha fica como está. | F6-D38. A função dá o nome da escola a toda a primeira pessoa da direção. Escreve em produção: o sim a este plano autoriza-o. |
| W02 **(vê-se)** | `GET /lesson-edits/week-offers?class_id=&week_start=` responde por todas as horas vazias da semana com um só carregamento e o mesmo `HandEditor.offer` de hoje. O pedido de uma hora mantém-se para a confirmação. Um feriado, um dia de FCT e uma hora passada não entram na resposta. | F6-D37. O ecrã nunca decide sozinho o que é possível. |
| W03 | Não há tabela de períodos. `scheduler_school_year_state` ganha uma só coluna, `published_until`: o último dia publicado. Tudo até lá é visível. O histórico fica em `scheduler_state_version_events`, com `entity_type="SCHEDULE_PUBLICATION"`. | F6-D07: com uma só data não pode haver buracos nem datas trocadas. O estado do ano já é a linha que todas as escritas bloqueiam. |
| W04 | Publicar, retirar, ligar e desligar gravam com `record_scheduler_change(future_impacting=False)`. | Só sobe `input_revision`. O aviso de "horário por atualizar" não acende (F6-I03), e um trabalho que escape a `W11` nunca se grava contra outra proteção. |
| W05 **(vê-se)** | Ao ligar a opção com um horário aprovado, fica publicado até domingo da semana em curso. Antes de o ano começar, nada fica publicado. Sem horário aprovado, publicar é recusado: "Aprove primeiro um horário." Ao desligar, apaga-se a data. | Ninguém perde a semana em que está. Sem horário aprovado, `published_dates` é sempre vazio, como a janela: a primeira geração usa todos os dias. |
| W06 **(vê-se)** | "Publicar até…" propõe o domingo da 4.ª semana. Conta da mais tardia de três datas: o dia seguinte ao período, segunda-feira desta semana, segunda-feira da primeira semana de aulas. Nunca passa de `hard_end_date`, nem de 12 semanas a contar de hoje ou do início do ano. No limite, o botão fica apagado e diz "Publicado até ao fim do ano" ou "Já tem 12 semanas publicadas". Retirar aceita uma data a partir do domingo desta semana. O pedido leva o último dia publicado que o ecrã mostrava. | F6-D02. Com o ano todo publicado, a geração não podia corrigir nada. A data mostrada evita publicar 8 semanas quando duas pessoas carregam ao mesmo tempo (F6-R05). |
| W07 **(vê-se)** | A proposta guarda "Aulas publicadas que mudam". Compara as aulas da versão ativa que hoje se veem (sem as retiradas por FCT) com as da proposta: hora, sala e professor. Só nos dias publicados que ainda não passaram. Junta as aulas de grupo que ficam num dia fechado. Cada sítio que tira uma aula regista a causa. São 14. Calendário: fecho da escola, turma sem aulas ou em FCT, troca de dia. Indisponível: professor, turma, sala, ou ocupados por reunião, cargo ou substituição. Regras: regra da escola, módulo adiado. Currículo: módulo retirado ou encurtado, disciplina retirada da turma, aulas juntadas ou separadas. Professor: mudou de professor, professor novo já ocupado. `Unavailability` passa a levar a origem. Uma diferença sem causa aparece como "Outra razão". | F6-D33. O `diff` de hoje não serve: as aulas que saem já não estão na base com que ele compara, e as protegidas ficam de fora. As contas do motor ficam iguais. |
| W08 **(vê-se)** | `I/publication.py` tem as duas únicas leituras: `visible_until` (vazio quer dizer sem limite), criada na 3, e `published_dates`, criada na 4. `load_snapshot` e `_booked_minutes` juntam `published_dates` à janela. A mudança de grelha começa no primeiro dia de aulas depois das duas. O fingerprint leva `published_until`. | F6-D06. Um só dono para a regra. |
| W09 **(vê-se)** | O corte da visibilidade aplica-se em `/schedule/week`, `/schedule/me/horizon`, `/teachers/{id}/roles/week`, nas duas rotas públicas e em `PUT` dos sumários, por `published_until`. Um sumário de uma aula por publicar dá `404` ao professor. Quem é direção **e** professor vê tudo. `/teachers/{id}/roles` continua a dar os cargos fixos da semana: são configuração, sem datas. | F6-I01. Os cargos encaixam nas horas livres: mostrá-los numa semana por publicar diria onde estão as aulas. |
| W10 | `/scheduler/status`, `/jobs/{id}`, `/drafts/current`, `/drafts/{id}/diff` e `/deadline-authorizations` passam a ser só da direção, em todas as escolas. | Estas rotas aceitam hoje qualquer membro ativo da escola. Mostram semanas por publicar, e nenhum ecrã de professor as pede. |
| W11 **(vê-se)** | Com um trabalho `QUEUED`, `RUNNING` ou `VALIDATING`, ou com uma proposta por aprovar, nada disto se faz: publicar, retirar, ligar, desligar. A resposta é `409`, com a frase do que fazer. | Uma geração demora minutos e ficaria perdida. Uma proposta desatualizada por uma publicação deixava a direção sem o botão de gerar: nada no planeamento tinha mudado. |
| W12 | `week_schedule` lê de uma vez os edifícios das turmas, os dias noutro edifício e os edifícios com grelha própria. Depois lê a grelha uma vez por edifício e dia. Lida para a escola inteira, devolve também a chave que junta as linhas de uma aula conjunta. Os cargos leem-se para todos os professores de uma vez, com a regra de `teacher_role_week`, que passa a chamar essa leitura. | F6-I04: o PDF e a grelha usam a mesma leitura. As consultas não podem crescer com o número de turmas. Hoje as conjuntas só se juntam quando se pede um professor ou uma sala. |
| W13 **(vê-se)** | O PDF faz-se na API, numa thread à parte, e segue na resposta. Uma exportação de cada vez por processo; a segunda espera até 20 s e depois recebe `503`. | 1,6 s e 1 MB não justificam o worker, que pode estar 10 minutos a gerar. |
| W14 **(vê-se)** | Até 12 semanas por exportação. Os professores sem aulas, cargos nem reuniões nessas datas não têm páginas. Todas as turmas ativas têm. | F6-D29. |
| W15 **(vê-se)** | Aulas seguidas iguais (disciplina, professor e sala) aparecem num só bloco. O professor vê primeiro a turma e a sala, e depois a disciplina. Um nome que não caiba em duas linhas leva um número, com o nome inteiro na página 2. Nunca se corta. Uma aula por repor diz "Sem aula". | C11, F6-R15. No protótipo, uma disciplina comprida numa aula de 1 hora ficava cortada. |
| W16 | O desenho é uma função pura, `backend/app/exports/timetable_pdf.py`: recebe valores e escreve num buffer, sem base de dados. O mesmo pedido dá os mesmos bytes (`invariant=1`). O IBM Plex Sans em TTF, com a licença, fica em `backend/app/exports/fonts/`. | F6-I05. O ficheiro do frontend só tem o alfabeto latino básico, e nomes como "Kovačić" ficavam sem letras. |
| W17 | Tabela `schedule_export`: escola, ano, tipo, datas, versão, `input_revision`, revisão, SHA-256, autor, data e, só no eSchooling, as linhas passadas. A revisão é um número por ano que só sobe quando a versão ou `input_revision` mudaram desde a última exportação. | F6-D13, F6-D26, F6-I05. "Revisão 12" lê-se; `input_revision` vai aos milhares. Publicar também a faz subir, o que não engana ninguém. |
| W18 **(vê-se)** | As linhas do eSchooling são uma função pura em `backend/app/exports/eschooling.py`. A passagem guarda só identificadores (turma, disciplina, professor, sala), data, horas e se houve aula. Uma falta decidida como "sem aula" é uma mudança; uma falta por decidir ainda não. A unidade é a hora de uma turma: uma aula de 2 horas conta 2, uma conjunta conta uma por turma. Comparar, por esta ordem: tirar as linhas iguais; mesma turma e hora com outra disciplina ou professor é "trocada"; só com outra sala é "mudou de sala"; mesma turma e disciplina noutra hora é "movida"; o resto foi criado ou removido. | F6-D21. As versões mudam no lugar com a edição à mão: sem guardar o que se passou, não há com que comparar. A `stable_key` não serve: a geração pode dar a mesma chave a outra aula. |
| W19 **(vê-se)** | Os códigos em falta agrupam-se por sala, turma, disciplina ou professor. O código escrito na página guarda-se no próprio registo, pelas rotas que já existem. O da disciplina vale para todas as turmas sem código próprio. | F6-D18. Menos campos para preencher. |
| W20 **(vê-se)** | Antes do modelo, a página diz "O ficheiro fica disponível quando a escola entregar o modelo oficial". Oferece a lista das aulas e das mudanças, para passar à mão, e o botão "Marcar como passado". | F6-D22, F6-D23. A direção já ganha a lista do que mudou. |
| W21 **(vê-se)** | Aulas de grupo com alunos de várias turmas e atividades sem disciplina vão para "Tratar à mão". As aulas conjuntas dão uma linha por turma. | F6-D19, F6-D20. O modelo pode mudar isto. |
| W22 **(vê-se)** | Se horas em dívida só cabiam em dias publicados, a geração não recusa. Essas horas ficam em dívida, e a proposta diz a turma, a disciplina e quantas são: "Recuperam-se depois do período publicado, com Criar aula, ou retirando semanas." Usa o mecanismo de `debt_after_substitutions`: tira da conta só a parte que nenhuma aula pode recuperar. Se também não coubessem sem o período publicado, tudo fica como hoje, com `DEBT_EXCEEDS_RECOVERY_CAPACITY`. | Uma falta normal não chega aqui: a hora perdida volta a ser hora por dar. Mas faltar à aula que recuperava outra hora, com as restantes já publicadas, recusava a geração da escola inteira por uma disciplina. |
| W23 **(vê-se)** | Repor o ano letivo apaga `published_until`. Os registos de exportação e de passagem ficam. Encurtar o ano só mexe em `published_until` se ele passar do novo fim: fica igual ao novo fim. Vazio continua vazio. | F6-D13. O horário novo começa sem nada publicado, mas o eSchooling continua a ter o que lá se pôs: a lista do que mudou diz o que corrigir. |
| W24 | A funcionalidade 7 não tem passos escritos. Quando o modelo chegar, compara-se com F6-D14 a D22 e escreve-se uma nota curta antes do código. | Não inventar o formato. |
| W25 | `_load_operational_reservations` e a leitura de `SchedulerRecoveryReservationV1` em `_load_baseline` passam a ler por ordem do identificador. Um teste baralha as linhas e exige a mesma impressão digital, para todas as listas de `load_snapshot`. | F6-D39. A ordem entra na impressão digital do pedido. A base de dados não a garante, e mudou durante os 5 minutos de uma geração. As 2 primeiras corridas de março desta medição perderam-se assim. |

## Inventário

| Área | Ficheiros | O que muda | Func. |
| :--- | :--- | :--- | :--- |
| Geração perdida | `I/snapshot.py` (`_load_operational_reservations`, `_load_baseline`) | `W25` | 0 |
| Nome no histórico | migração nova, `backend/scripts/e2e_clerk_state.py`, `test_session_bootstrap_integration.py` | `W01` | 1 |
| Criar aula | `I/manual_edit.py` (`class_offers`), `endpoints/lesson_edits.py`, `components/WeekGrid.jsx` (`canCreate`), `components/schedules/CreateLessonModal.jsx`, `pages/Schedules.jsx` | `W02` | 2 |
| Dados da publicação | `I/publication.py` (novo), `models.py`, `schemas.py`, `S/settings_service.py`, `S/school_year_reset_service.py`, `S/scheduler_state_service.py` (`reset_year`), `core/error_catalog.py` | `W03` a `W06` | 3 |
| Quem vê o quê | `endpoints/schedule.py`, `endpoints/scheduler.py`, `endpoints/roles.py`, `S/schedule_service.py`, `S/public_timetable_service.py`, `S/free_rooms_service.py` | `W09`, `W10` | 3 |
| Ecrãs | `pages/Schedules.jsx`, `MySchedules.jsx`, `PublicTimetable.jsx`, `FreeRooms.jsx`, `SchoolConfig.jsx`, `features/schoolConfig/` | F6-D34 | 3 |
| Proteção | `I/snapshot.py`, `I/substitute_facts.py`, `S/grid_change_service.py`, `S/scheduler_fingerprint_service.py` | `W08` | 4 |
| Aulas publicadas que mudam | `D/capacity.py`, `D/candidate.py`, `I/snapshot.py`, `application/publishing.py`, `I/proposals.py`, `components/schedules/DraftPanel.jsx` | `W07` | 4 |
| Aviso no painel | `S/dashboard_service.py`, `components/dashboard/AlertBar.jsx` | F6-D08 | 4 |
| PDF | `I/operations.py`, `S/role_service.py`, `backend/app/exports/`, `backend/requirements*`, `endpoints/exports.py`, `api/api.py`, `components/appNavigation.js`, `App.jsx` | `W12` a `W17` | 5 |
| eSchooling | `backend/app/exports/eschooling.py`, `endpoints/exports.py`, página **Exportar**, `/config` | `W18` a `W21` | 6 |

Cada tabela nova entra em `backend/scripts/privacy.py`. Cada ficheiro novo entra em `scripts/test-plan.mjs`.

## Riscos novos

| ID | Perigo | Cenário | Resultado exato |
| :--- | :--- | :--- | :--- |
| F6-R59 | Geração perdida | 20 substituições marcadas; mudar a ordem física das linhas entre pôr em fila e gravar | A mesma impressão digital; a proposta grava-se |
| F6-R19 | Nome da escola | Criar uma escola com a pessoa "Ana Exemplo" | O membro chama-se "Ana Exemplo", não o nome da escola |
| F6-R20 | Correção de nomes | Três linhas: nome igual ao da escola com conta "Ana"; igual, sem nome na conta; nome escrito à mão | Muda só a primeira |
| F6-R21 | Resposta da semana | As horas possíveis da semana contra o pedido de cada hora, em 5 turmas | Iguais em todas as horas vazias |
| F6-R22 | Tempo de Criar aula | Semana de uma turma com 34 horas vazias, no ano real | Até 2 s; o mesmo número de consultas com 9 ou com 34 horas |
| F6-R23 | Aviso falso | Publicar com o horário em dia | O estado continua em dia; `planning_revision` não muda |
| F6-R24 | Dois cliques | Duas pessoas publicam ao mesmo tempo, com o período a acabar a 7 de fevereiro | Uma publica até 7 de março; a outra recebe `409`; nunca 4 de abril |
| F6-R25 | Pela API | Um professor pede o estado, um trabalho, a proposta atual, as diferenças e as autorizações | `403` nas cinco rotas, com a opção ligada ou desligada |
| F6-R26 | Cargos | Um professor pede os cargos de uma semana por publicar | Lista vazia |
| F6-R27 | Salas livres | Dia por publicar, dentro dos 14 dias | Estado "por publicar" e 0 salas |
| F6-R28 | Sumário escondido | Um professor regista o sumário de uma aula por publicar, pelo identificador | `404`; nada se grava |
| F6-R29 | Substituições | Sugerir um substituto cuja disciplina acaba num dia publicado, fora da janela | As horas publicadas contam como ocupadas, tal como as da janela |
| F6-R30 | Mudança de grelha | Mudar a grelha com o período até 7 de março | A grelha nova começa a 8 de março |
| F6-R31 | Troca de dia | Trocar um dia publicado e gerar | As aulas mudam e estão todas em "Aulas publicadas que mudam", com "Troca de dia" |
| F6-R32 | Edição à mão | Mover, criar e remover num dia publicado, e gerar | A geração mantém as três mudanças |
| F6-R33 | Causa certa | Uma aula publicada para cada uma das 14 causas de `W07` | As mesmas aulas que saíam antes, e a causa certa em cada uma |
| F6-R34 | Fim do ano | Hoje é 30 de junho, o período acabou a 27 e o ano acaba, no limite, a 2 de julho | Propõe 2 de julho e aceita; 3 de julho é recusado |
| F6-R35 | Consultas do PDF | Exportar 2 e 36 turmas, 2 e 65 professores | O mesmo número de consultas |
| F6-R36 | PDF igual à grelha | 36 turmas e 65 professores, 4 semanas, com uma substituição, uma aula por repor, uma conjunta e uma de grupo | As mesmas aulas que `week_schedule`, uma a uma |
| F6-R37 | Letras | Professor "Šárka Kovačić" e disciplina "Ação & Coração" | O texto tirado do PDF é igual |
| F6-R38 | Revisão | Exportar duas vezes; mudar uma aula; exportar | Revisões 12, 12 e 13 |
| F6-R39 | Mudança desfeita e mudança de sala | Passar, mover uma aula e desfazer; depois mudar só a sala de outra | 0 mudanças; depois 1, "mudou de sala" |
| F6-R40 | Código próprio | Disciplina com código, e uma turma com código próprio | A turma sai com o dela; as outras com o da disciplina |
| F6-R41 | Falta depois da passagem | Numa semana já passada: uma falta substituída, uma "sem aula" e uma por decidir | 2 mudanças; a terceira aparece quando for decidida |
| F6-R42 | Dívida que não cabe | Uma disciplina com 3 aulas de 1 hora por dar, todas publicadas, a primeira a recuperar uma falta. Falta-se a essa. Depois o mesmo, com a opção desligada e a janela a cobrir as 3 aulas | Gera, com 1 hora à espera, nessa turma e disciplina; com a opção desligada, a recusa de hoje |
| F6-R43 | Sem horário | Publicar sem horário aprovado; depois gerar pela primeira vez | `409`; a primeira geração usa todos os dias do ano |
| F6-R44 | Proposta à espera | Publicar com uma proposta por aprovar, e outra vez depois de a aprovar | `409` e a proposta continua aprovável; depois publica |
| F6-R45 | A gerar | Publicar com um trabalho em fila e com um a correr | `409` nos dois; o trabalho acaba e grava a proposta |
| F6-R46 | Contagens | 3 faltas por decidir no período, 2 fora dele, 12 horas por colocar no ano | O diálogo mostra 3 e 12 |
| F6-R47 | Professor novo | Trocar o professor de um módulo com 2 aulas publicadas; numa delas o novo está ocupado | A lista mostra as 2: uma "mudou de professor", outra "professor novo já ocupado" |
| F6-R48 | Aviso de não publicado | Exportar um dia dentro e um dia fora do período | O aviso aparece só com o dia de fora |
| F6-R49 | ZIP | 36 turmas e 65 professores | 101 ficheiros, sem nomes repetidos; dois professores com o mesmo nome dão dois ficheiros |
| F6-R50 | Dois edifícios | Escola com 1 e com 2 edifícios | Sem nome do edifício; com o nome do edifício em cada aula |
| F6-R51 | Limite | Pedir 12 semanas e 12 semanas e 1 dia | Ficheiro; `422` |
| F6-R52 | Ao mesmo tempo | Três exportações juntas, com uma lenta | Todas certas, ou `503` com "Tente dentro de momentos" depois de 20 s; nunca meio ficheiro |
| F6-R53 | Repor o ano | Publicar, exportar, passar e repor o ano | Nada publicado; os registos ficam; a revisão seguinte é maior |
| F6-R54 | Avisos do painel | 8 dias, 7 dias, 0 dias e 1 dia depois do fim | Nada; aviso; aviso; aviso vermelho |
| F6-R55 | Sábado | Grelha com sábado num só edifício | A coluna de sábado aparece só nas turmas e professores com aulas nesse dia |
| F6-R56 | Período esquecido | O período acabou há 3 semanas; publicar | Propõe 4 semanas desde segunda-feira desta semana; as 3 semanas passadas ficam visíveis |
| F6-R57 | Mudança de hora | Período que acaba a 28 de março | O último dia protegido e visível é 28 de março, na hora de Lisboa |
| F6-R58 | Aula de grupo | Fechar a escola num dia publicado com 1 aula de grupo | A aula de grupo está na lista, com "Continua marcada num dia fechado" |
| F6-R60 | Antes do ano | Ligar a opção em agosto e publicar, com aulas a começar a 13 de setembro de 2027 | Nada publicado ao ligar; propõe domingo, 10 de outubro |
| F6-R61 | Nada publicado | Repor o ano a meio de fevereiro, aprovar um horário novo e publicar | Propõe 4 semanas desde segunda-feira desta semana |
| F6-R62 | Fim do ano publicado | Publicado até `hard_end_date`; 3 dias antes e 1 dia depois do fim | Nenhum aviso; botão apagado com "Publicado até ao fim do ano" |
| F6-R63 | Retirar e desligar | C01, C04, C05 e C09 pela API; retirar, ligar e desligar com uma proposta por aprovar | O resultado de cada critério; `409` nos três |
| F6-R64 | Encurtar o ano | Passar o fim de 2 de julho para 25 de junho, com publicado até 7 de março, até 2 de julho e sem nada publicado | 7 de março; 25 de junho; nada publicado |

## Funcionalidades

Cada uma é um pull request que o responsável pode experimentar. Os passos são internos. Caminhos de teste relativos a `backend/tests/`; testes de base de dados em `integration/committed/`.

### 0. A geração já não se perde (C18) — pequena, `[MOTOR]`

| Passo | Teste primeiro | Prova |
| :--- | :--- | :--- |
| Leitura com ordem fixa (`W25`) | R59 em `test_scheduler_v1_recovery.py` | `integration -- -k "scheduler_v1 or snapshot"`; `critical --scope backend` |

### 1. O histórico mostra a pessoa (C17) — pequena

| Passo | Teste primeiro | Prova |
| :--- | :--- | :--- |
| Função e correção de linhas (`W01`) | R19 e R20 em `contracts/test_session_bootstrap_integration.py` e num teste da migração | `integration -- -k "session_bootstrap or rls_database"`; auditoria de migrações |

### 2. Criar aula só onde dá (C14 a C16) — média

| Passo | Teste primeiro | Prova |
| :--- | :--- | :--- |
| 2a. Resposta da semana (`W02`) | R21, R22 em `test_lesson_create_remove_api.py` | `integration -- -k "lesson_create or lesson_places"` |
| 2b. Ecrã 3A | `WeekGrid.test.jsx`, `CreateLessonModal.test.jsx` | `npm run verify:checks`; `e2e --project app -- -g "criar aula"` |

### 3. Publicar 4 semanas (C01 a C05, C09, C20) — média

| Passo | Teste primeiro | Prova |
| :--- | :--- | :--- |
| 3a. Migração, opção, publicar e retirar (`W03` a `W06`, `W11`, `W23`) | R05, R23, R24, R34, R43 a R46, R56, R60, R61, R63, R64 em `test_publication_api.py` | `integration` completo + auditoria de migrações |
| 3b. O servidor corta (`W09`, `W10`) | R01, R02, R12, R25 a R28 em `test_publication_visibility.py` | `integration -- -k "publication or public_timetable or free_rooms or roles_meetings or week_schedule"` |
| 3c. Faixa em Horários e opção em `/config` | `SchedulesPublication.test.jsx`, `SchoolConfigPublication.test.jsx` | `npm run verify:checks` |
| 3d. Professor, link das turmas e salas livres | Testes das três páginas | `e2e --project app -- -g "publicar"`: publicar, abrir como professor e sem sessão, retirar |

### 4. As semanas publicadas não mudam (C06 a C08, C19) — média, `[MOTOR]`

| Passo | Teste primeiro | Prova |
| :--- | :--- | :--- |
| 4a. Uma só conta dos dias protegidos (`W08`) | R04, R29, R30, R57 em `test_publication_protection.py`; R32 com edição à mão | `integration -- -k "publication or snapshot or grid_change or substitute"`; `fast --scope backend -- -k scheduler` |
| 4b. Motivos e lista na proposta (`W07`, `W22`) | R33 e R47 sem base de dados; R03, R31, R42 e R58 numa geração | `critical --scope backend`; `integration -- -k "proposal or publication"` |
| 4c. Ecrã da proposta e aviso no painel | `DraftPanel.test.jsx`, `Dashboard.test.jsx` com R54 e R62 | `npm run verify:checks` |
| 4d. Primeira aceitação local, `--phase 6` | `unit/test_school_acceptance_phase6.py` | Aceitação local, ao lado da revisão |

### 5. PDF e página Exportar (C10, C11, C21, C22) — média

| Passo | Teste primeiro | Prova |
| :--- | :--- | :--- |
| 5a. Leitura sem repetição (`W12`) | R35 em `test_query_budgets.py`; respostas iguais às de antes | `integration -- -k "query_budgets or week_schedule or roles_meetings or operations"` |
| 5b. Desenho (`W15`, `W16`) | R11 a R13, R15, R37, R55 sem base de dados, a ler o texto e as posições do PDF | `fast --scope backend -- -k timetable_pdf` |
| 5c. Rota e registo (`W13`, `W14`, `W17`) | R14, R17, R36, R38, R48 a R52 em `test_exports_api.py` | `integration` completo + auditoria de migrações |
| 5d. Página Exportar | `Exports.test.jsx` | `npm run verify:checks`; `e2e --project app -- -g "exportar"` |

### 6. Preparar o eSchooling (C12, C13) — média, não espera o modelo

| Passo | Teste primeiro | Prova |
| :--- | :--- | :--- |
| 6a. Opção, linhas e códigos em falta (`W18`, `W19`, `W21`) | R07, R08, R18, R40 em `test_eschooling_api.py` | `integration -- -k "eschooling or external_codes"` |
| 6b. Passagem e mudanças | R09, R39, R41, R53 no mesmo ficheiro | A mesma |
| 6c. Ecrã (`W19`, `W20`) | `ExportsESchooling.test.jsx` | `npm run verify:checks`; `e2e --project app -- -g "eschooling"` |

### 7. O ficheiro oficial — bloqueada por A01

Escreve o `.xlsx` a partir das linhas da funcionalidade 6: F6-D14, F6-I08, F6-R10, F6-R16. Termina com uma importação verdadeira feita pela escola.

### 8. Fecho — pequena

Aceitação completa, guias de `02`, `05`, `06` e `09`, Glossário, tutorial, D06 do horário público e nota de passagem.

## Ordem e paralelo

| Faixa | Sequência | Ficheiros quentes |
| :--- | :--- | :--- |
| A | 0 → 1 → 3 → 4 → 6 | `snapshot.py`, `settings_service.py`, `scheduler_state_service.py` |
| B | 2 → 5a e 5b → (3 em `main`) → 5c e 5d | `manual_edit.py`, `WeekGrid.jsx`, `operations.py`, `role_service.py` |

8 vem no fim das duas. 7 vem quando o modelo chegar.

- A ordem do documento antigo mudou. A 0 vem primeiro porque atinge qualquer escola a meio do ano. Os restos vêm a seguir: são pequenos e a direção já os usa.
- 5c e 5d leem o último dia publicado (F6-D11, D12): esperam pela 3. A 6 espera pela 5, mesmo estando na outra faixa.
- Publicar divide-se em duas entregas: a 3 dá o que se vê, a 4 dá o que não muda. A opção só se recomenda à escola depois da 4. O texto da faixa só promete a proteção a partir da 4.
- O eSchooling divide-se no que já se sabe (6) e no ficheiro (7).
- Ficheiros comuns às duas faixas: `Schedules.jsx` (2 e 3), `schemas.py`, `models.py`, `privacy.py`, `error_catalog.py` e `test-plan.mjs`. Quem entrega em segundo refaz sobre `main`. A funcionalidade 2 entra em `main` antes de 3c começar.
- Cada migração recebe o número no dia da entrega. A segunda faixa a entregar refaz a sua `down_revision`.
- A funcionalidade 6 usa a página e a tabela de registo da 5.

## Seguro em produção porque

| Func. | Porquê |
| :--- | :--- |
| 0 | Só fixa a ordem de uma leitura. Os trabalhos em fila no momento da entrega podem ter de ser repetidos uma vez |
| 1 | Só muda nomes iguais ao da escola. Contar as linhas antes e depois, sem mostrar nomes |
| 2 | Tira botões que não funcionavam. As regras são as mesmas |
| 3, 4 | A opção nasce desligada. Desligada, `published_dates` é vazio e a impressão digital do pedido ao motor é igual |
| 5 | Página nova. A leitura mais leve prova-se igual à antiga |
| 6 | A opção nasce desligada |

## Rastreabilidade

| Decisão, invariante ou risco | Funcionalidade |
| :--- | :--- |
| F6-D01 a D04, D07, D09, D10, D34 | 3 |
| F6-D05, D06, D08, D33 | 4 |
| F6-D11 a D13, D24 a D32, D35 | 5 |
| F6-D15 a D23, D36 | 6; D14 e o ficheiro de D22 na 7 |
| F6-D37, D38, D39 | 2, 1 e 0 |
| F6-I01, I03 | 3 |
| F6-I02 | 4 |
| F6-I04 | 5 e 6 |
| F6-I05, I07 | 5 |
| F6-I06 | 6 |
| F6-I08 | 7 |
| F6-I09 | 3, 4 e 6 |
| F6-R01 a R64 | A coluna "Teste primeiro". R06 em 3b; R10 e R16 em 7 |

## Aceitação com dados reais

Corre localmente e nunca em CI, com `backend/scripts/school_acceptance.py --handover-dir <caminho> --phase 6`. Cumpre os 5 pontos de [PHASE_6_DELIVERY.md](PHASE_6_DELIVERY.md#verification-procedure). Além deles:

1. Com a opção desligada, `--phase 5` dá as mesmas aulas que em `08e37ee0`.
2. Um verificador independente compara as 4 semanas publicadas antes e depois da geração, lendo as aulas da base de dados. Cada diferença tem de estar na lista da proposta.
3. O tempo, a memória e os furos comparam-se com as medições deste documento, na mesma máquina e sem mais nada a correr.
4. Medidas novas: publicar (até 2 s), exportar os dois PDF (até 10 s, até 50 MB a mais) e verificar o eSchooling (até 5 s).
5. O ciclo completo da direção: decidir as faltas, gerar, aprovar, publicar e exportar. Contar os cliques e o tempo sem a geração.

## Related Documents

- [Programa](README.md)
- [Fase 6 — Entregar](PHASE_6_DELIVERY.md)
- [Command Reference](../00_getting_started/COMMAND_REFERENCE.md#verification-by-change-type)
