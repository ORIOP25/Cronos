# WBS — Fase 1, Dados da escola

## Purpose

Decompõe [PHASE_1_SCHOOL_DATA.md](PHASE_1_SCHOOL_DATA.md) em slices. As decisões `F1-D`, os invariantes `F1-I` e os riscos `F1-R` vivem nesse documento.
Este WBS acrescenta só o que a leitura do código e dos dados reais obrigou a decidir (`W`) e os riscos novos (`F1-R22` a `F1-R43`).

**Base:** `main` em `a54bda79`, última migração `0011_reservation_release`. **Fase 0:** CI verde em #272 e `Deploy check` verde em `main`.

## Intended Reader

O orquestrador, os implementadores de cada lane e o revisor independente.

## Prerequisites

O sim do responsável às propostas marcadas com **(vê-se)**.

## Decisões do plano

| ID | Decisão | Razão |
| :--- | :--- | :--- |
| W01 | Corrige F1-D13. Em cada módulo conjunto, o professor é o mesmo em todas as turmas. Módulos conjuntos diferentes podem ter professores diferentes. O motor divide a junção por professor. Um módulo conjunto tem as mesmas horas em todas as turmas: uma diferença é recusada ao editar e ao importar. No motor usa as horas completas da turma e o dado em todas as atribuições, e compara-se por módulo, horas e ordem relativa, não pelo número de sequência. | 12 das 47 disciplinas conjuntas têm 2 a 4 professores nos módulos conjuntos. |
| W02 **(vê-se)** | Um módulo cujo professor está inativo guarda esse professor, aparece como "Sem professor ativo" e bloqueia a geração. | 88 módulos, 77 com horas. `curricular_assignment.teacher_id` não aceita nulo, e as horas dadas precisam de uma atribuição. |
| W03 | Um módulo sem nenhum professor é aviso na DSD. Os seus sumários ficam "por resolver", com essa causa. | Não há atribuição onde creditar. Nos dados reais não acontece. |
| W04 | Quando todos os módulos de uma atribuição mudam para um professor que ainda não a tem, muda-se o professor da própria atribuição, como hoje. Nos outros casos, a antiga fecha nas horas dadas e a nova fica com o resto (F1-D12). | O caso comum fica como está e conserva a dívida. |
| W05 | Ao dividir, a dívida aberta dos módulos que mudam é anulada na atribuição antiga e criada na nova, com a mesma `origin` e `origin_date` e a revisão seguinte. | `_claims_for_log` procura por `origin` em toda a escola. A dívida continua cancelável. `_ensure_debt_claim` passa a usar a maior revisão dessa `origin` mais 1, para não colidir. As tabelas de dívida só aceitam `INSERT`. |
| W06 **(vê-se)** | Uma aula publicada mantém o seu professor até se aprovar um novo horário. Na atualização, as aulas passadas mantêm o professor gravado e as futuras usam o atual. | `scheduler_lesson_v1` é imutável para a aplicação. Hoje a troca aparece logo em todas as aulas, incluindo as passadas. |
| W07 | Uma aula dada por A e aprovada depois de o módulo passar para B conta no módulo, na atribuição de A. O resto de B baixa. Uma dívida decidida depois da troca vai para o dono atual do módulo. Uma substituição já planeada segue a mesma regra. | Sem isto, a hora ia para outro módulo ou era recusada. |
| W08 | O ficheiro de sumários só manda nas turmas que traz. Nelas, até ao corte, são anulados com registos contrários os créditos de aulas, de substituições e de acertos manuais feitos antes da importação. A pré-visualização conta-os. Depois da importação, uma aula ou substituição do Cronos com data até ao corte nunca dá crédito, e deixa de bloquear a geração se estava por aprovar. | F1-D28 e F1-I03. Um ficheiro parcial não pode apagar as horas das outras turmas. |
| W09 | Cada sumário credita a atribuição do titular atual do módulo. A linha importada guarda quem deu a aula. A revisão de uma origem `import:` é a maior da escola para essa origem mais 1. | F1-D32. Cobre as 313 aulas dadas por outro professor. |
| W10 | As estimativas nunca entram no registo de horas. Descontam ao ler o plano, por ordem, sem passar o saldo menos a dívida aberta. Se o professor não tem módulo na turma, descontam no próximo módulo da disciplina. Se não há saldo, não descontam e há um aviso. | 23 linhas sem módulo do professor; 17 sem saldo. As 818 continuam a ser estimadas. |
| W11 | Nas turmas com corte, uma aula passada depois do corte e sem registo conta como comprometida e é reprojetada. Se não couber no saldo, passa a histórico sem crédito, com aviso. | Hoje `split_consumed_lessons` e `_reproject_baseline` recusavam a geração. |
| W12 **(vê-se)** | Numa aula conjunta com horas diferentes entre turmas, a turma atrasada recupera sozinha, pela regra J12 que já existe. A importação mostra as diferenças. | 29 módulos e 86 horas de diferença nos sumários reais. |
| W13 **(vê-se)** | Se desaparecerem mais de 10% das linhas já importadas de uma turma, a importação pede confirmação. | Fecha F1-D35. |
| W14 **(vê-se)** | A turma chama-se como no ficheiro, e esse é o seu código. O curso são as letras antes do hífen. Os anos de início e fim deduzem-se do ano letivo ativo. Uma disciplina nova fica com o tipo de sala "Normal". Tudo é editável. | A DSD não traz estes campos. 36 turmas, 23 cursos. |
| W15 | A DSD e os sumários exigem o ano letivo configurado. Sem ele, a importação explica o que falta e liga a `/config`. | `curricular_assignment` exige ano letivo. |
| W16 | A importação nunca retira nem dá acesso à aplicação. Um professor inativo na DSD com acesso ativo fica como está, com aviso. Um professor ou uma turma que não vem no ficheiro não muda. | Arquivar chama a Clerk. |
| W17 | Um professor precisa de email ou de número de processo. Nos CSV de disponibilidade e presença, a coluna do email aceita o número de processo quando não há email. | Sem isto, estes professores não se podiam identificar nos CSV atuais. |
| W18 | A ordem própria de uma turma grava-se em todos os módulos da disciplina ou em nenhum. `uq_curricular_requirement_sequence` passa a `DEFERRABLE INITIALLY DEFERRED`. | Misturar ordens cria repetidos; trocar dois módulos viola a unicidade a meio. |
| W19 | O servidor reconhece o ficheiro. Um par de endpoints: `POST /imports/workbook/validate` e `/commit`. | Cumpre F1-D15 sem leitor de `.xlsx` no browser. |
| W20 | "Ativo" só é verdadeiro com `Sim`. Vazio é inativo. | Os 27 inativos têm a célula vazia, e não `Não` como diz HO-02. |
| W21 | Com os sumários desligados, ninguém regista "Aula dada", nem a administração. As faltas e as decisões continuam. Uma mudança de grelha deixa de exigir registo das aulas passadas. | F1-D37 e G09. Sem isto, `grid_change_service` bloqueava para sempre. |
| W22 | Um módulo sem minutos para um professor não cria requisito. Uma atribuição sem módulos sai do plano: as suas aulas passadas são histórico e as futuras são libertadas. Uma aula passada sem registo, numa atribuição já fechada, é histórico sem crédito, com aviso. | `ASSIGNMENT_WITHOUT_REQUIREMENTS` e `PROTECTED_LESSON_EXCEEDS_CURRICULUM` parariam a escola inteira. |
| W23 | Uma aula publicada com uma `teaching_unit_key` que já não existe liga-se à unidade pela sua atribuição e pelos seus módulos. O histórico registado nunca dá `JOINT_PUBLISHED_LESSONS_CONFLICT`. | As chaves dependem do primeiro módulo do segmento, e mudar de professor muda os segmentos. |
| W24 | Editar o currículo, importar a DSD e importar sumários projetam logo a turma e a disciplina afetadas, na mesma transação. | Hoje só a geração cria atribuições. Sem isto, não há onde creditar antes da primeira geração. |
| W25 | A escolha da direção para uma linha por resolver mantém-se nas importações seguintes. Repor o ano letivo anula as linhas importadas e limpa o corte. | Fecha F1-D31; a reposição anula créditos e mantém o mesmo ano. |

## Contratos novos

| Nome | Sentido |
| :--- | :--- |
| `scheduler/domain/class_curriculum.py` | Regra pura: módulos efetivos da turma e horas dadas por atribuição → requisitos por professor. Dono = horas da turma menos o dado nas outras atribuições; antigo = fechado no dado (F1-I02). |
| `scheduler/infrastructure/class_modules.py` | Única leitura de professor, horas e ordem efetivos (`coalesce` com a ligação e o catálogo). Todos os leitores do inventário passam por aqui. |
| `scheduler_lesson_v1.teacher_id` | `teacher.id`. Preenchido em `0013`; `NOT NULL` só em `0014`, porque a migração corre antes do código novo. |
| `imported_lesson` | Uma linha por `school_year_id` + `class_id` + `subject_id` + número de lição. Estados `GIVEN`, `ESTIMATED`, `UNRESOLVED`, `IGNORED`, `ANNULLED`. |
| `school_import` | Ano letivo, nome, data, SHA-256, tipo, corte, totais e autor de cada importação (F1-I08). |
| `estimate_minutes` em `lesson_history_policy.py` | Regra pura de W10. O motor e os ecrãs usam a mesma. |
| Origem dos créditos (C04) | `lesson-log:`, `manual-adjust:` e, novo, `import:` |

## Inventário acrescentado

O inventário do documento da fase foi confirmado em `a54bda79`. Leitores que ele não lista:

| Ficheiro | O que lê | Slice |
| :--- | :--- | :--- |
| `scheduler/infrastructure/proposals.py` | Escreve as aulas e copia o histórico: grava o professor | S6 |
| `services/lesson_approval_service.py`, `api/v1/endpoints/schedule.py` | Professor da aula e permissão para a registar | S6 |
| `services/internship_flow_service.py`, `resource_removal.py` | Atribuição por turma e disciplina | S8 |
| `services/subject_service.py` | Horas e ordem do catálogo, ao editar a disciplina | S8 |
| `services/bulk_import_policy.py` | Email como chave do professor, na validação e nos modelos | S2 |
| `services/member_service.py`, `teacher_service.py` | Histórico, referências e turmas do professor: têm de ver o professor de cada módulo | S8 |
| `services/grid_change_service.py` | Aulas passadas sem registo | S3, S19 |
| `services/school_year_reset_service.py` | Reposição do ano | S18b |
| `backend/scripts/privacy.py` (`PRIVACY_TABLES`) | Tabelas novas da escola | S12, S17 |
| `_load_operational_reservations` em `snapshot.py` | Substituições planeadas até ao corte | S19 |

Migrações: `class_subject_module` só tem `SELECT,INSERT,DELETE`; falta `UPDATE` para `cronos_app`. `cronos_migrator` tem `BYPASSRLS`, por isso preenche as aulas existentes.

## Riscos novos

| ID | Perigo | Cenário | Resultado exato |
| :--- | :--- | :--- | :--- |
| F1-R22 | Corte | 20 aulas planeadas até ao corte, 22 no ficheiro, 1 aula passada depois do corte, módulo com 22 horas | A geração não falha; a aula fica no histórico sem crédito; há 1 aviso; saldo 0 |
| F1-R23 | Aprovação tardia | A envia a aula de M2, M2 passa para B, a direção aprova | M2 sobe 60 minutos; B perde 60 por dar; nenhum outro módulo muda |
| F1-R24 | Ordem | Trocar M1 e M2 numa turma e sincronizar | Sequências trocadas, sem erro; a outra turma não muda |
| F1-R25 | Conjunta | M1 conjunto com A, M2 conjunto com B, nas mesmas duas turmas | Duas unidades conjuntas, uma por professor; `outcome == "COMPLETE"`; M1 e M2 podem correr em paralelo |
| F1-R26 | Dívida | Falta em M2 com 60 minutos de dívida, M2 passa para B, a falta é anulada | Dívida aberta 60 depois da troca; 0 depois de anular; nunca negativa |
| F1-R27 | Conta dupla | Substituição planeada com data até ao corte e a mesma aula no ficheiro | Conta uma vez no saldo |
| F1-R28 | Ficheiro parcial | Importar 2 turmas, depois um ficheiro só com uma | A outra turma fica igual; 1 aviso |
| F1-R29 | Professor inativo | Módulo com horas e titular arquivado | Geração bloqueada com a turma, a disciplina e o módulo; horas dadas mantidas |
| F1-R30 | Acesso | DSD marca inativo um professor com acesso ativo | Acesso igual; zero operações Clerk; 1 aviso |
| F1-R31 | Acerto manual | Acerto de +60, depois importar, depois importar outra vez | O acerto é anulado na primeira; a segunda dá zero alterações |
| F1-R32 | Aula conjunta | Duas turmas com 10 e 8 horas do mesmo módulo conjunto de 25 | 15 horas conjuntas e 2 horas só da turma atrasada |

| F1-R33 | Conjunta | M2 conjunto de 25 horas, com 10 e 8 dadas por A, passa para B nas duas turmas | `outcome == "COMPLETE"`; cada turma acaba com 25 horas |
| F1-R34 | Atribuição vazia | A tem M1 e M2 publicados e nada dado; M1 passa para B e M2 para C | `COMPLETE`; A sem aulas futuras |
| F1-R35 | Módulo acabado | M1 todo dado por A passa para B | B sem requisito de M1; progresso 100%; nenhum erro |
| F1-R36 | Chave publicada | A tem M0 separado acabado e M1 conjunto; M1 passa para B, que já tinha outro módulo conjunto | A atualização é `COMPLETE`; as aulas passadas mantêm-se, uma a uma |
| F1-R37 | Aprovação depois do corte | Aula de 5 de dezembro por aprovar, corte a 7, importar e depois aprovar | 60 minutos no total; a geração não fica bloqueada antes da aprovação |
| F1-R38 | Falta decidida tarde | A falta em M2, M2 passa para B, a direção decide "furo" | Dívida de 60 na atribuição de B |
| F1-R39 | Revisão da dívida | M2 vai e volta entre A e B; a falta passa a "furo", "dada" e "furo" | Dívida aberta 60; nenhum erro 500 |
| F1-R40 | Reposição do ano | Importar, repor o ano, importar o mesmo ficheiro | As mesmas horas da primeira importação |
| F1-R41 | Escolha guardada | Resolver uma linha, importar o ficheiro do mês seguinte | O módulo escolhido mantém-se; zero linhas repetidas |
| F1-R42 | Grelha | Sumários desligados, aulas passadas sem registo, mudar a grelha | A proposta de grelha não fica bloqueada |
| F1-R43 | Aula sem registo | Atribuição fechada nas horas dadas e a aula de ontem sem registo | A geração não falha; a aula é histórico sem crédito; 1 aviso |

## Slices

Caminhos relativos a `backend/app/`, `backend/tests/` e `frontend/src/`. Os testes novos de base de dados ficam em `integration/committed/`.
Cada slice atualiza o guia que muda. Tamanho: S até 30 minutos, M até 90.

| ID | PR | Comportamento | Write set | Teste primeiro | Prova | Depende | Tam. |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| S1 | 1 | Campos: número de processo, conta opcional só em `scheduler_only`, dois interruptores. A restrição usa `IS NOT DISTINCT FROM`, para recusar um administrador sem conta | `models.py`, `schemas.py`, migração `0012` | Restrições em `test_teacher_without_account.py` | `integration -- -k teacher_without_account` | — | M |
| S2a | 1 | Professor sem conta: criar, listar, editar, arquivar, dar acesso; nunca chega à Clerk | `services/member_*.py`, `teacher_service.py` | R05 (sem geração), R06, R14 | `integration -- -k "teacher_without_account or members_api"` | S1 | M |
| S2b | 1 | Os CSV aceitam o número de processo quando não há email | `bulk_import_policy.py`, `bulk_import_service.py` | W17 em `test_bulk_import.py` | `integration -- -k bulk_import` | S2a | M |
| S3 | 1 | Interruptores: bloquear registo, contar logo, o que bloqueia a geração, recusar com pendentes | `settings_service.py`, `scheduler/infrastructure/jobs.py`, `operations.py`, `queries.py`, `dashboard_service.py`, `lesson_approval_service.py`, `grid_change_service.py`, `endpoints/org_settings.py` | R15, R16, R42, F1-D38 em `test_lesson_switches.py` | `integration -- -k "lesson_switches or lesson_approval"` | S1 | M |
| S4 | 1 | Equipa: número de processo, "Sem acesso", dar acesso pede email | `pages/Members.jsx`, `features/members/`, `features/imports/data.js` (textos do email), `tutorialApiAdapter.js` | `Members.test.jsx` | `fast --scope frontend -- Members.test.jsx` | S2b | M |
| S5 | 1 | `/config`: interruptores; menu, horário do professor e painel respeitam-nos | `features/schoolConfig/`, `appNavigation.js`, `MySchedules.jsx`, `LessonApprovals.jsx`, `Dashboard.jsx` | `SchoolConfigLessonSwitches.test.jsx` | `fast --scope frontend -- SchoolConfigLessonSwitches.test.jsx` | S3 | M |
| S6 | 2 | `[MOTOR]` Cada aula guarda e devolve o seu professor; colunas por módulo; chave da atribuição com professor | `models.py`, `schemas.py`, `scheduler/infrastructure/models.py`, migração `0013`, `proposals.py`, `operations.py`, `occurrences.py`, `lesson_approval_service.py`, `dashboard_service.py`, `endpoints/schedule.py`, `tests/_support/scheduler_v1.py` | Trocar o professor não muda o das aulas passadas, em `test_lesson_teacher.py` | `integration -- -k lesson_teacher` | PR 1 | M |
| S7 | 2 | `[MOTOR]` Requisitos por professor, horas e ordem da turma | `domain/class_curriculum.py`, `infrastructure/class_modules.py`, `curriculum.py`, `progress.py` | R02, R24 em `unit/test_class_curriculum.py` e `test_module_teachers.py` | `integration -- -k module_teachers` | S6 | M |
| S8 | 2 | `[MOTOR]` Todos os leitores usam os valores da turma | `class_service.py`, `dashboard_service.py`, `grid_change_service.py`, `preflight_service.py`, `scheduler_fingerprint_service.py`, `school_readiness_service.py`, `internship_flow_service.py`, `resource_removal.py`, `subject_service.py`, `member_service.py`, `teacher_service.py` | R02 (painel), R29; professor só num módulo tem histórico e vê a sua turma | `integration -- -k "module_teachers or fingerprint or readiness or query_budgets"` | S7 | M |
| S9a | 2 | `[MOTOR]` Mudar professor, horas ou ordem: mover ou dividir a atribuição, projetar logo, somar o progresso da turma | `class_service.py`, `curriculum.py`, `progress.py`, `operations.py` | R03, R04, R35, F1-I02, F1-I05 em `test_module_teacher_change.py` | `integration -- -k module_teacher_change` | S8 | M |
| S9b | 2 | `[MOTOR]` Dívidas, aprovações e substituições depois da troca | `progress.py`, `occurrences.py`, `operations.py`, `domain/debt.py` | R23, R26, R38, R39, F1-I04 | `integration -- -k module_teacher_change` | S9a | M |
| S10a | 2 | `[MOTOR]` Unidades de ensino com vários professores e junções divididas por professor | `domain/teaching_units.py`, `snapshot.py`, `joint_lesson_policy.py`, `joint_lesson_service.py`, `occurrences.py` | R01, R19, R25, R33 em `test_module_teacher_engine.py` | `integration -- -k "module_teacher_engine or joint_lesson"` | S9b | M |
| S10b | 2 | `[MOTOR]` Atualizar um horário publicado depois da troca | `snapshot.py`, `proposals.py`, `domain/candidate.py` | R34, R36, R43, R17 | `integration -- -k "module_teacher_engine or recovery"`; `fast --scope backend -- -k scheduler` | S10a | M |
| S11 | 2 | "Disciplinas e Professores": professor, horas e ordem por módulo | `endpoints/classes.py`, `pages/ClassSubjects.jsx`, `ClassDetails.jsx`, `features/catalog/`, tutorial | `ClassSubjects.test.jsx` | `fast --scope frontend -- ClassSubjects.test.jsx` | S10b | M |
| S12 | 3 | Códigos do eSchooling guardados e editáveis; registo de importações | `models.py`, `schemas.py`, migração `0014`, `scripts/privacy.py`, serviços e formulários de turma, disciplina, sala | R14 em `test_external_codes.py` | `integration -- -k external_codes` | PR 2 | M |
| S13 | 3 | Ler `.xlsx` com limites e reconhecer a DSD; gerador de ficheiros inventados | `services/workbook_reader.py`, `school_plan_policy.py`, `tests/_support/school_workbooks.py`, `requirements` | R18, cabeçalho trocado com a célula exata | `fast --scope backend -- -k "workbook or school_plan"` | S12 | M |
| S14 | 3 | Pré-visualização: o que muda, pares conjuntos, cargas, avisos e perguntas | `school_plan_policy.py`, `school_plan_service.py`, `endpoints/imports.py` | R11 (dedução), R12, F1-D22, F1-I06 | `integration -- -k school_plan` | S13 | M |
| S15 | 3 | Gravar tudo ou nada; importar outra vez | `school_plan_service.py`, `joint_lesson_service.py` | R05, R13, R30; segunda importação = zero alterações | `integration -- -k school_plan` | S14 | M |
| S16 | 3 | `/imports` aceita a DSD: resumo, alunos das turmas novas, perguntas | `pages/BulkImport.jsx`, `features/imports/` | `SchoolPlanImport.test.jsx` | `fast --scope frontend -- SchoolPlanImport.test.jsx` | S14 | M |
| S17 | 4 | Ler e classificar os sumários | `models.py`, `schemas.py`, migração `0015`, `scripts/privacy.py`, `lesson_history_policy.py`, gerador de testes | R20, módulo desconhecido fica por resolver, número repetido | `fast --scope backend -- -k lesson_history` | PR 3 | M |
| S18a | 4 | Gravar as horas dadas em lote, repetir, anular e resolver linhas | `lesson_history_service.py`, `progress.py`, `endpoints/imports.py` | R08, R09, R11, R14, R28, R41, F1-I01, F1-I06, F1-I08 | `integration -- -k lesson_history` | S17 | M |
| S18b | 4 | O ficheiro manda até ao corte: anular créditos do Cronos, aprovações tardias, repor o ano | `lesson_history_service.py`, `operations.py`, `lesson_approval_service.py`, `jobs.py`, `school_year_reset_service.py` | R10, R31, R37, R40, F1-I03 | `integration -- -k "lesson_history or lesson_approval or school_year_reset"` | S18a | M |
| S19 | 4 | `[MOTOR]` O gerador respeita o corte e as estimativas | `snapshot.py`, `domain/candidate.py`, `scheduler_fingerprint_service.py`, `grid_change_service.py` | R07, R21, R22, R27, R32 em `test_lesson_history_engine.py` | `integration -- -k lesson_history_engine` | S18b | M |
| S20 | 4 | Ecrã: corte, resumo, linhas por resolver; horas estimadas à parte na turma e no painel | `BulkImport.jsx`, `features/imports/`, `ClassDetails.jsx`, `Dashboard.jsx`, `dashboard_service.py`, `class_service.py` | `LessonHistoryImport.test.jsx` | `fast --scope frontend -- LessonHistoryImport.test.jsx` | S18b | M |

## Lanes

| PR | Lanes | Ficheiros quentes |
| :--- | :--- | :--- |
| 1 | 0: S1. Depois, em paralelo, A: S2a → S2b → S4 e B: S3 → S5 | `models.py`, `schemas.py`, migração |
| 2 | Uma só: S6 → S7 → S8 → S9a → S9b → S10a → S10b → S11 | Todos os do motor |
| 3 | 0: S12. Depois A: S13 → S14 → S15. B: S16, a partir do commit de S14 | `models.py`, `schemas.py`, migração, `endpoints/imports.py` |
| 4 | 0: S17 → S18a → S18b. Depois, em paralelo, A: S19 e B: S20 | `models.py`, `schemas.py`, migração, `progress.py` |

Os slices `[MOTOR]` usam Sonnet 5.5 high. Os outros usam Sonnet 5.5 medium. Cada pull request tem um revisor novo, Opus 5.5 high.

## Pull requests

| PR | Merge sozinho porque | Prova local antes do PR | Cenário E2E |
| :--- | :--- | :--- | :--- |
| 1 | Campos opcionais; interruptores ligados | `integration` completo (migração) | `members/`: criar professor sem email; `operations/`: desligar os sumários |
| 2 | Valores vazios herdam; R17 prova o mesmo horário | `integration` completo; `fast --scope backend -- -k scheduler` | `readiness/class-module-selection.spec.js`: professor por módulo |
| 3 | Ficheiro novo em `/imports`; os CSV ficam iguais | `integration` completo | `readiness/school-plan-import.spec.js` |
| 4 | Ficheiro novo; sem corte, o histórico lê-se como hoje | `integration` completo | `readiness/lesson-history-import.spec.js` |

Cada spec nova entra na área `catalogo` de `scripts/test-plan.mjs`. Os ficheiros novos de serviços também.

## Rastreabilidade

| Decisão ou risco | Slices |
| :--- | :--- |
| F1-D01 a D05, W16, W17 | S1, S2a, S2b, S4, S15 |
| F1-D06 a D13, W01, W04 a W07, W18, W22 a W24 | S6 a S11 |
| F1-D14 a D25, W02, W03, W14, W15, W19, W20 | S8, S12 a S16 |
| F1-D26 a D35, W08 a W13, W25 | S17 a S20 |
| F1-D36 a D40, W21 | S3, S5 |
| F1-I01 a I08 | S18a, S9a, S18b, S9b, S9a, S14 e S18a, S2a, S18a |
| F1-R01 a R43 | A coluna "Teste primeiro" de cada slice é a lista de referência. |

## Aceitação com dados reais

Segue a [Verification Procedure da fase](PHASE_1_SCHOOL_DATA.md#verification-procedure), com a ordem corrigida: primeiro o calendário (W15), depois as salas, a DSD e os sumários.
Números a acrescentar aos de controlo: 88 módulos com professor inativo, 12 disciplinas conjuntas com vários professores, 29 módulos conjuntos com horas diferentes.
Medir a gravação da DSD e dos sumários. Acima de 30 segundos, parar e rever antes do pull request.

A geração com os dados reais não faz parte desta fase. Há módulos sem professor ativo, e há turmas que só cabem depois da fase 2.

## Related Documents

- [Programa](README.md)
- [Fase 1 — Dados da escola](PHASE_1_SCHOOL_DATA.md)
- [Command Reference](../00_getting_started/COMMAND_REFERENCE.md#verification-by-change-type)
