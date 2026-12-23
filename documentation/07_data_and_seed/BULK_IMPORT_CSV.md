# Importação administrativa CSV

## Objetivo

`/imports` permite a um administrador adicionar dados em várias secções.
O sistema verifica todos os ficheiros antes de gravar.

Pode utilizar Excel ou Google Sheets.
O sistema aceita vírgula ou ponto e vírgula como separador.
O sistema aceita UTF-8 com ou sem BOM.
Cada ficheiro pode ter até 1 MB.
A página agrupa as secções CSV em três passos: `Dados da escola` (salas, disciplinas, cursos, professores, atribuições), `Regras do horário` (disponibilidades e presença) e `Horas já dadas` (horas antes do Cronos), além da importação do plano da escola em `.xlsx`.
`IMPORT_STEPS` em `frontend/src/features/imports/data.js` define os passos.
Uma única área recebe todos os ficheiros, escolhidos ou arrastados.
O ecrã lê a primeira linha de cada ficheiro e coloca-o na secção cujos cabeçalhos coincidem (`detectImportResource`).
Um ficheiro sem cabeçalhos reconhecidos fica de fora e o ecrã indica o nome.
Um segundo ficheiro para a mesma secção substitui o primeiro e o ecrã indica a troca.
O servidor continua a validar cada ficheiro.
Depois de remover um ficheiro selecionado, pode selecionar o mesmo ficheiro novamente.
Alterar ou remover ficheiros limpa a pré-visualização. Respostas de verificações anteriores não apresentam resultados nem erros dessa seleção antiga.

## Modelos oficiais

Os modelos estão disponíveis em `/api/v1/imports/templates/{resource}`.
`/api/v1/imports/templates?resource=…&resource=…` devolve vários modelos num ZIP; cada passo da página usa-o no botão `Descarregar os modelos deste passo`.
Um modelo que não se pode gerar, por exemplo uma disponibilidade sem blocos na grelha, faz falhar o ZIP com o mesmo erro do modelo isolado.
Cada modelo fixo usa ponto e vírgula, CRLF, BOM e uma linha de exemplo.
Substitua ou apague a linha de exemplo antes de importar.
Os dois modelos de disponibilidade são a exceção: são gerados a partir dos dados da escola e não têm linha de exemplo; sem dados trazem só o cabeçalho.

Um conjunto completo de exemplo, com 48 turmas e 16 cursos, está em [`sample_import_48_classes/`](sample_import_48_classes/).
Use-o para testar a importação num ambiente descartável.

| Secção | Ficheiro | Cabeçalhos exatos |
| --- | --- | --- |
| Salas | `Cronos_Salas_Template.csv` | `Nome da sala;Tipo de sala;Capacidade` |
| Disciplinas e módulos | `Cronos_DisciplinasEModulos_Template.csv` | `Nome da disciplina;Tipo de sala;Nome do módulo;Código do módulo;Horas do módulo;Ordem do módulo` |
| Cursos e turmas | `Cronos_CursosETurmas_Template.csv` | `Sigla do curso;Nome do curso;Nome da turma;Ano escolar;Ano de início;Ano de fim;Número de alunos;Sala da turma` |
| Professores e competências | `Cronos_ProfessoresECompetencias_Template.csv` | `Nome do professor;Email do professor;Nome da disciplina` |
| Atribuições | `Cronos_Atribuicoes_Template.csv` | `Sigla do curso;Nome da turma;Nome da disciplina;Email do professor` |
| Disponibilidade das turmas | `Cronos_DisponibilidadeTurmas_Template.csv` | `Sigla do curso;Nome da turma;Dia` e uma coluna por hora de início |
| Disponibilidade dos professores | `Cronos_DisponibilidadeProfessores_Template.csv` | `Nome do professor;Email do professor;Dia` e uma coluna por hora de início |
| Presença dos professores | `Cronos_PresencaProfessores_Template.csv` | `Nome do professor;Email do professor;Hora de almoço;Mínimo de horas por presença;Furo máximo (horas)` |
| Horas já dadas antes do Cronos | `Cronos_HorasJaDadas_Template.csv` | `Sigla do curso;Nome da turma;Nome da disciplina;Ordem do módulo;Código do módulo;Nome do módulo;Nome do professor;Horas do módulo;Horas já dadas` |

Os cabeçalhos devem manter nomes, ordem e quantidade. As colunas opcionais da secção seguinte são a exceção.
Os modelos antigos, com cabeçalhos em inglês, deixam de ser aceites.
Valores entre aspas podem conter vírgulas ou ponto e vírgula.

Uma linha de Atribuições cria a ligação turma–disciplina e marca todos os módulos da disciplina (D03).
O CSV não escolhe módulos por turma.
Depois da importação, ajuste a seleção em `/courses/:courseId/classes/:classId/subjects`.

## Tipos de sala

A coluna `Tipo de sala` escreve o **nome** de um tipo de sala da escola, igual ao nome que aparece em `/api/v1/room-types`: `Normal`, `Laboratório`, `Ginásio`, `Artes` ou um tipo criado pela escola. O nome é comparado sem distinguir maiúsculas ou acentos.

- Um nome que a escola já usa liga a sala ou a disciplina a esse tipo.
- Um nome que a escola ainda não tem cria um tipo novo. O mesmo nome nas salas e nas disciplinas cria um só tipo, mesmo com grafias diferentes.
- Um nome arquivado restaura esse tipo, com o mesmo identificador.
- Um nome igual ao de um tipo de outra escola cria um tipo novo nesta escola. Nunca usa o tipo de outra escola.
- Uma célula vazia devolve `room_type_invalid`, com a mensagem «Escreva o tipo de sala.».
- Um nome com mais de 60 caracteres devolve `room_type_invalid`, com a mensagem «Escreva um nome de tipo com até 60 caracteres.».

Os tipos novos são criados antes das salas e das disciplinas. Salas e disciplinas ficam ligadas ao tipo pelo identificador; o resto da secção não muda.

## Colunas opcionais de salas e disciplinas

Os modelos descarregados trazem estas colunas depois das colunas da tabela. Um ficheiro sem elas continua a ser aceite. Cada coluna presente pode vir em qualquer ordem, depois das colunas fixas. A importação só cria salas e disciplinas novas, por isso não muda as existentes.

| Ficheiro | Coluna | Valor | Vazia ou ausente |
| --- | --- | --- | --- |
| Salas | `Computadores` | Número inteiro de 0 a 10000 | 0 |
| Salas | `Cursos` | Siglas de cursos da escola ou do ficheiro de cursos, separadas por vírgulas | Sem preferência |
| Disciplinas e módulos | `Tecnológica`, `Um só turno`, `Concentrada`, `Precisa de computadores` | `Sim` ou `Não` | Não |
| Disciplinas e módulos | `Mínimo de tempos seguidos`, `Máximo de tempos seguidos`, `Máximo de tempos por dia` | Número inteiro de 1 a 12 | Sem regra |

- Uma disciplina com várias linhas pode indicar os valores em qualquer linha. Dois valores diferentes devolvem `parent_contradiction`.
- O mínimo não pode passar o máximo, e nenhum dos dois pode passar o máximo por dia (`block_rule_invalid`).
- Uma disciplina tecnológica sem mínimo, máximo e máximo por dia fica com 2, 4, 4 e um só turno. Um «Não» em «Um só turno» mantém-se.
- Uma sigla desconhecida em `Cursos` devolve `course_not_found`.

## Sala da turma

A coluna `Sala da turma` do ficheiro Cursos e turmas é opcional e é a última. Uma célula vazia deixa a turma em Automática (o Cronos escolhe).

- O valor é o nome de uma sala ativa da escola ou de uma sala do ficheiro de salas do mesmo lote. Não distingue maiúsculas nem acentos.
- A sala tem de ter lugares para os alunos da turma, indicados em `Número de alunos`.
- Um nome sem sala devolve `home_room_not_found`, com a mensagem «Sala não encontrada. Escreva o nome de uma sala existente ou do ficheiro de salas.».
- Uma sala sem lugares devolve `home_room_capacity`, com a mensagem «A sala {nome} não tem lugares para os {n} alunos da turma.». Se o nome já começa por «Sala», a mensagem usa «A {nome}», como no ecrã da turma.
- Os dois erros indicam a linha e a coluna `Sala da turma`.
- Preencher a sala sem os outros campos da turma devolve `class_partial`.
- A coluna só se aplica a turmas novas. As turmas existentes não mudam; altere-as na página da turma.
- O `commit` define a sala da turma depois de criar as salas e as turmas.

## Disponibilidade das turmas

A secção `Disponibilidade das turmas` atualiza a disponibilidade semanal das turmas.
O modelo é dinâmico: a função pura `render_availability_template` monta-o a partir da grelha visível, das turmas não arquivadas e das marcas guardadas.

- As colunas fixas são `Sigla do curso`, `Nome da turma` e `Dia`.
- Cada coluna seguinte é uma hora de início distinta da grelha visível, por ordem.
- Há uma linha por turma e por dia com blocos, ordenadas por sigla, turma e dia.
- Uma hora sem bloco nesse dia fica com a célula vazia.

A grelha visível tem de existir. Sem blocos, o pedido do modelo devolve `400` com `A escola ainda não configurou blocos.`

As células aceitam `Aulas` ou `Adicionais`, sem distinguir maiúsculas ou acentos. `Cargos` só existe para professores e dá erro nesta secção.
Uma célula vazia, um dia sem linha ou uma hora sem bloco ficam em branco (turma indisponível nesse bloco).
Os nomes antigos dão erro e não se grava nada; a mensagem diz o que escrever: `Preferencial` passa a `Aulas`, `Evitar` a `Adicionais`, `Impossível` a célula em branco e `Neutro` a `Aulas` ou `Adicionais`.
Uma turma que ainda não entregou a disponibilidade está livre em todo o lado e o modelo mostra `Aulas` em todas as células.
Um dia aceita o nome com ou sem `-feira`, acentos e maiúsculas.
As horas aceitam `H:MM`, `HH:MM` e `HH:MM:SS`.

A validação recusa cada situação com a sua mensagem.
As mensagens exatas e as regras de cabeçalho estão em `backend/app/services/bulk_import_policy.py` (`_validate_availability` e `_parse_availability_file`).
O campo do erro numa célula é o título da coluna, por exemplo `08:30`.
Uma turma pode existir ou vir no mesmo lote, no ficheiro de Cursos e turmas.

Cada turma do ficheiro fica com a grelha inteira do ficheiro e passa a ter a disponibilidade entregue. As turmas ausentes ficam iguais.
O `commit` aplica as grelhas depois de criar cursos, turmas e atribuições.
`created_counts["class_availability"]` conta as turmas atualizadas.

## Disponibilidade dos professores

A secção `Disponibilidade dos professores` atualiza a disponibilidade semanal dos professores.
O modelo é dinâmico: a função pura `render_availability_template` monta-o a partir da grelha visível, dos professores ativos e das marcas guardadas.

- As colunas fixas são `Nome do professor`, `Email do professor` e `Dia`.
- Cada coluna seguinte é uma hora de início distinta da grelha visível, por ordem.
- Há uma linha por professor ativo e por dia com blocos, ordenadas por nome sem distinguir maiúsculas, email e dia.
- Cada célula traz a marca atual (`Aulas`, `Adicionais` ou `Cargos`); uma marca em falta fica em branco.
- Uma hora sem bloco nesse dia fica com a célula vazia.
- Se algum professor alterna duas semanas, o modelo tem a coluna `Semana` depois de `Dia`, com uma linha por semana (1 e 2) para esses professores e `1` para os outros.

As marcas são as da secção das turmas, com `Cargos` também aceite. A coluna `Semana` é opcional (`1` ou `2`; vazia conta como `1`).
O ficheiro não liga nem desliga a alternância: uma linha com `Semana` 2 de um professor sem alternância dá erro.
O ficheiro só substitui as semanas que traz; a outra semana, a data de início da alternância e as escolhas de almoço ficam como estão.
O email identifica o professor, sem distinguir maiúsculas; o nome só serve para ler o ficheiro e não é validado.
Um professor sem email (sem conta) escreve-se com o número de processo na coluna `Email do professor`, que o modelo preenche assim. Os zeros à esquerda mantêm-se e o número é da escola. Ver [Membros e acesso](../02_domain_model/MEMBERS_AND_ACCESS.md).
Um professor arquivado ou sem a capacidade de professor dá erro; retire a linha ou reative-o na Equipa.
Um professor novo pode vir no mesmo lote, no ficheiro de Professores e competências.

Cada professor do ficheiro fica com a grelha inteira do ficheiro (nas semanas que traz) e passa a ter a disponibilidade entregue. Os professores ausentes ficam iguais.
O `commit` aplica as grelhas dos professores depois das grelhas das turmas, pela função `teacher_service.set_teacher_availability`.
`created_counts["teacher_availability"]` conta os professores atualizados.

## Presença dos professores

A secção `Presença dos professores` atualiza a regra de presença opcional de cada professor.
O modelo é dinâmico: a função pura `render_teacher_presence_template` monta-o a partir dos professores ativos e da regra atual.

- Os cabeçalhos são `Nome do professor`, `Email do professor`, `Hora de almoço`, `Mínimo de horas por presença` e `Furo máximo (horas)`.
- Há uma linha por professor ativo, por ordem de nome, com a regra guardada.
- Nomes e emails dos professores são só de leitura.

O email, ou o número de processo de um professor sem email, identifica o professor, com a mesma procura da secção Professores.
Pode já existir ou vir no mesmo lote, no ficheiro de Professores.
Um email desconhecido ou de outra organização é recusado com a linha e a coluna.

`Hora de almoço` aceita `Sim` ou `Não`, sem distinguir maiúsculas ou acentos. Uma célula vazia vale `Sim`.
O mínimo vazio quer dizer sem regra. O furo vazio com um mínimo vale 1 hora.
O mínimo aceita inteiros de 1 a 12; o furo aceita inteiros de 0 a 12. Um furo sem mínimo é recusado.
Cada linha substitui os três valores desse professor. Os professores ausentes ficam iguais.

As mensagens exatas estão em `backend/app/services/bulk_import_policy.py` (`_validate_teacher_presence`).
O campo do erro é `email`, `lunch`, `minimum_hours` ou `max_gap_hours`.

O `commit` aplica a presença depois de criar os professores.
Cada professor alterado regista uma alteração do motor.
`created_counts["teacher_presence"]` conta os professores alterados.

## Horas já dadas antes do Cronos

A secção `opening_hours` regista as horas que cada módulo de cada turma já tinha dadas antes de a escola usar o Cronos.
O modelo é dinâmico: `render_opening_hours_template` monta-o com um módulo selecionado por linha, só das turmas do ano letivo ativo.
Sem ano letivo configurado, o `GET /templates/opening_hours` responde `bad_request` com `public_context.reason = "no_school_year"`.

- A linha é identificada por curso, turma, disciplina e `Ordem do módulo` (a ordem da turma, a partir de 1). O nome do módulo, se preenchido, tem de coincidir.
- `Nome do professor` e `Horas do módulo` são só de leitura. As horas do módulo são as da turma, não as do catálogo.
- `Horas já dadas` vem vazia sem registo, ou com o valor registado agora; carregar o modelo sem o mudar não altera nada.
- A célula vazia não altera, `0` apaga, e uma linha ausente deixa a turma igual. Aceita decimais com vírgula ou ponto (`12,5`), em minutos inteiros.

As regras e as mensagens estão em `bulk_import_policy.py` (`_validate_opening_hours`). Os erros levam linha e `field = hours_given` (ou `module_order`):
`class_reference_missing`, `subject_reference_missing`, `module_reference_missing`, `duplicate_in_batch`, `hours_invalid`, `hours_negative`,
`hours_above_module` (mais horas do que o módulo tem na turma), `hours_above_counted` (com as horas já contadas por outras origens, passa o módulo),
`module_without_teacher`, `hours_above_open_debt` (as horas por recuperar não deixam espaço), `class_ambiguous` e `module_ambiguous` (duas turmas com o mesmo nome no curso, ou dois módulos com a mesma ordem; só com a célula preenchida), `hours_refused` (o registo recusou o valor no `commit`) e `school_year_missing` (sem linha).
Um valor igual ao já registado não repete as validações. Uma linha sem a última coluna (o Excel apaga-a quando está vazia) lê-se como célula vazia.
O aviso `joint_hours_differ` marca um módulo conjunto com horas dadas diferentes entre as turmas; não impede o `commit`.

O `commit` bloqueia o ano letivo antes de validar, projeta as disciplinas afetadas e grava tudo ou nada, por `opening_hours_service.commit_opening_hours`.
A origem é `opening:{ano}:{turma}:{módulo}`, no professor atual do módulo. Uma correção anula o líquido registado, mesmo com outro professor, e grava o valor novo com revisão seguinte.
Estas horas nunca saldam dívida de faltas. O `reset` do ano letivo anula-as com as restantes.
A pré-visualização traz `counts["opening_hours"]` (linhas com valor) e `counts["opening_hours_changed"]`, e um item por linha alterada fora do limite de 100.
`created_counts["opening_hours"]` conta os módulos alterados.
A página `/imports` mostra a secção como terceiro passo, sem pasta de modelos, e a pré-visualização como tabela antes/depois por módulo; sem módulos alterados diz "Nada mudou nas horas já dadas.".
A página da turma mostra `hours_before_cronos` em cada módulo e `before_cronos_until`, o dia anterior à primeira aula do primeiro horário publicado (depois de um reset, só contam publicações posteriores a ele). Uma redução manual do progresso conta contra estas horas.

## Comparação e pré-visualização

Os tipos de sala novos aparecem na lista `Tipos de sala novos` e no contador `room_types`. Um tipo arquivado que volta também conta como novo.
As linhas de disponibilidade ficam fora do limite de 100 itens da pré-visualização.
Cada item traz `changed_blocks`: o número de blocos (por semana) da versão visível em que a marca nova difere da guardada.
Uma marca em falta é branco nos dois lados; um recurso que ainda não entregou conta como `Aulas` em todo o lado.
As turmas aparecem por `changed_blocks` decrescente, depois sigla e turma.
Os professores aparecem por `changed_blocks` decrescente, depois nome sem distinguir maiúsculas e email.
Uma grelha que fica toda em branco depois da importação (contando as semanas que o ficheiro não substitui) dá o aviso `all_blocks_blank`; a importação continua.

## Pedido e respostas

```json
{
  "files": {
    "rooms": {
      "filename": "Cronos_Salas_Template.csv",
      "content_base64": "..."
    }
  }
}
```

`POST /api/v1/imports/validate` devolve `200`, mesmo com problemas de dados.
A resposta mantém `can_commit`, `preview.counts` e `issues`.
A interface apresenta apenas os resumos, problemas e avisos.

`POST /api/v1/imports/commit` devolve `201` quando grava tudo.
O pedido volta a ser verificado antes de gravar.
Uma falha impede qualquer gravação parcial.

## Segurança e integridade

- Todos os endpoints exigem `AdminActor` e usam a organização da sessão.
- O conjunto descodificado pode ter até 5 MB.
- Cada ficheiro pode ter até 5.000 linhas.
- Ficheiros inválidos recebem uma mensagem de leitura comum.
- Salas, disciplinas, cursos e professores novos não podem repetir dados existentes.
- Nomes de disciplinas e siglas de cursos arquivados podem ser reutilizados; o histórico mantém os registos originais.
- Cursos, turmas e disciplinas podem ser usados nas atribuições.
- Uma linha de Atribuições marca todos os módulos da disciplina na turma.
- Um professor existente não pode ser usado numa atribuição.
- Um professor indicado numa atribuição deve estar no mesmo pedido.
- O professor importado recebe acesso `scheduler_only`.
- A validação não grava nem chama serviços externos.

## Relatório

O relatório da interface chama-se `Cronos_Relatorio_Importacao.csv`.
Usa ponto e vírgula e BOM para compatibilidade com Excel.
Os cabeçalhos são `Tipo`, `Secção`, `Linha`, `Campo` e `Mensagem`.
Os valores de tipo são `Erro` e `Aviso`.

## Plano da escola (.xlsx)

Além dos CSV, o servidor lê o ficheiro do plano da escola com as folhas `DSD`, `Matrizes` e `Abreviaturas` (as outras folhas são ignoradas).
As colunas leem-se pelas posições que constam de `HEADERS` em `school_plan_policy.py`, e um cabeçalho diferente é um erro com a célula e o valor esperado.
A turma é `Ano` + `Curso` sem separador, e a ordem dos módulos é a ordem das linhas.
O leitor (`workbook_reader.py`) recusa ficheiros acima dos limites que as constantes do módulo definem, antes de ler qualquer XML, e nunca devolve um erro 500: um ficheiro ilegível ou que não é o plano devolve `kind` nulo e uma explicação.

`POST /api/v1/imports/workbook/validate` devolve a pré-visualização e não grava nada.
Compara o ficheiro com a escola: professor pelo número de processo, turma pelo código e depois pelo nome, disciplina pelo nome e módulo pela disciplina e código.
Um valor herdado e o mesmo valor explícito contam como iguais.
Só mudam turmas que o ficheiro lista, e professores, turmas e disciplinas que o ficheiro não traz ficam como estão.
Os detalhes listam professores e turmas que já existem; as turmas novas vêm resumidas, e a pré-visualização pergunta o número de alunos de cada uma.

Um módulo com zero horas é conjunto com a única turma do mesmo ano que tem todos esses módulos com horas e o mesmo professor.
Com duas candidatas, um grupo conjunto já existente decide; sem grupo, a pré-visualização pergunta e `can_commit` fica falso.
Sem candidata, ou com uma resposta que não é candidata, é erro.
Sem ano letivo ativo, `can_commit` é falso. O corpo tem o limite de 8 MiB, como nos CSV.

`POST /api/v1/imports/workbook/commit` (só administradores, `201`) volta a validar dentro da transação e grava tudo ou nada.
Bloqueia primeiro o ano letivo e o seu estado e só depois lê a escola; se `can_commit` for falso, devolve `422` com a pré-visualização em `detail.context`, como o commit dos CSV.
`school_plan_writer.py` aplica a comparação com escritas em lote e projeta as disciplinas de cada turma tocadas uma só vez, no fim (`project_with_moved_debt`).

- Professores novos são `scheduler_only`, sem conta nem convite e sem chamadas ao Clerk. Um marcado inativo entra arquivado. Um existente sem acesso é arquivado; com acesso fica ativo e o commit devolve o aviso `teacher_access_kept`. O próprio `UPDATE` do arquivo só atua sem conta e sem acesso, por isso um professor que ganhou acesso entre a leitura e a escrita também fica ativo, com o mesmo aviso. Um professor sem número de processo com o mesmo nome (único) recebe o número do ficheiro.
- Disciplinas e módulos novos entram no catálogo com as horas e a ordem da primeira turma que os traz. Uma importação nunca muda as horas nem a ordem de um módulo que já existe no catálogo; a turma guarda valores próprios só onde diferem do catálogo, e a ordem própria é de todos os módulos da disciplina nessa turma ou de nenhum.
- Um módulo retirado da turma deixa a seleção, anula a dívida aberta nele e fecha nas horas já dadas, que ficam no registo; um módulo que muda de professor mantém as horas dadas com o professor antigo.
- Cada conjunto de turmas ligadas por módulos a zero horas numa disciplina é um grupo conjunto. O ficheiro é a verdade: criar, juntar, separar, trocar ou desfazer grupos não aplica a regra J19 dos ecrãs e as horas dadas ficam em cada turma. O commit liberta primeiro os membros dos grupos tocados (`release_import_groups`), apaga os que o ficheiro termina (também quando todas as turmas largam a disciplina, listado como `joint_changed` sem destino) e reescreve os outros com `write_import_group`; um grupo da escola é reaproveitado no máximo uma vez. Um módulo conjunto tem de ter as mesmas horas e o mesmo professor em todas as turmas do grupo (`joint_module_differs`). Um `can_commit` verdadeiro nunca acaba em `409` por causa do próprio plano.
- Uma disciplina que volta à turma, ou um módulo do catálogo que entra nela, também respeita as horas já dadas mais a dívida (`module_hours_below_given`, `module_hours_below_debt`). Uma ligação turma-disciplina de um ano anterior da turma nunca é lida nem reescrita, e as novas ficam no ano guardado da turma. O ficheiro que só muda códigos não regista alteração de planeamento, por isso não torna uma proposta pendente obsoleta.
- Turmas novas criam o curso em falta, usam o número de alunos das respostas e recebem os códigos externos; um código escrito à mão nunca é apagado por uma célula vazia.
- Cada commit escreve uma linha em `school_import` (ficheiro, SHA-256, totais, autor), também o segundo do mesmo ficheiro. `record_scheduler_change` (`BULK_IMPORT`) só corre quando algo mudou, por isso importar duas vezes o mesmo ficheiro dá zero alterações e nenhuma projeção nova.

## Source map

- Política e parser: `backend/app/services/bulk_import_policy.py`
- Serviço transacional: `backend/app/services/bulk_import_service.py`
- API: `backend/app/api/v1/endpoints/imports.py`
- Cliente e relatório: `frontend/src/features/imports/data.js`
- Interface: `frontend/src/pages/BulkImport.jsx`
- Plano da escola: `backend/app/services/workbook_reader.py`, `school_plan_policy.py`, `school_plan_diff_policy.py`, `school_plan_service.py`, `school_plan_writer.py`
