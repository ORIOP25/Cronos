# Fase 6 — Entregar

## Purpose

A direção publica as próximas semanas, passa-as para o eSchooling e imprime os horários. No fim desta fase, a escola pode usar o Cronos a sério.
**Mudanças:** M30–M32. **Programa:** [README](README.md).

## Intended Reader

O orquestrador da fase 6.

## Prerequisites

- Fase 5 fechada.
- Pergunta A01: o modelo oficial do eSchooling. Sem ele, o PR 3 não começa. Os PR 1 e 2 avançam.
- Ler antes: [School Configuration](../02_domain_model/SCHOOL_CONFIGURATION.md), [Public Class Timetable](../02_domain_model/PUBLIC_CLASS_TIMETABLE_TECH_SPEC.md), [Design System](../06_frontend_ux/DESIGN_SYSTEM.md).
- Skills: `cronos-backend`, `cronos-scheduler`, `cronos-frontend`, `cronos-frontend-designer`.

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
| F6-D02 | (G) A direção publica as próximas 4 semanas com um clique. Pode escolher outras datas. |
| F6-D03 | (G) Professores, alunos e o link público veem só as semanas publicadas. |
| F6-D04 | (T) **Publicar por períodos** é uma opção da escola. Desligada, tudo fica visível depois de aprovado, como hoje. |
| F6-D05 | (G) As semanas publicadas ficam protegidas. Gerar de novo não lhes mexe. Só mudam com faltas, substituições e edição à mão. |
| F6-D06 | (T) O período publicado junta-se à janela de estabilidade que já existe. Uma aula está protegida se estiver numa ou noutra. |
| F6-D07 | (T) Os períodos publicados não têm buracos. O seguinte começa no dia a seguir ao anterior. |
| F6-D08 | (T) O painel avisa quando faltam 7 dias para o período acabar. |
| F6-D09 | (T) Publicar com horas por colocar ou regras por confirmar é permitido. Mostra quantas são. |
| F6-D10 | (T) Despublicar só é possível nas semanas que ainda não começaram. |

### Datas à escolha (M31, M32)

| ID | Decisão |
| :--- | :--- |
| F6-D11 | (G) Ao exportar, a direção escolhe o primeiro e o último dia. Por omissão, o último período publicado. |
| F6-D12 | (H) Exportar e publicar são ações separadas. Pode exportar-se uma semana não publicada, com aviso. |
| F6-D13 | (T) Cada exportação fica registada: quem, quando, datas, versão e resumo criptográfico do ficheiro. O ficheiro não fica guardado. |

### eSchooling (M31)

| ID | Decisão |
| :--- | :--- |
| F6-D14 | (G) O ficheiro segue o modelo oficial à letra. Cabeçalhos, folhas, ordem e colunas sem uso ficam como no modelo. |
| F6-D15 | (H) Uma linha por hora de aula. Colunas conhecidas: data, início, 60 minutos, ano, turma, disciplina, número de processo e sala. |
| F6-D16 | (H) Os valores saem dos códigos da fase 1 (M07). O da disciplina pode depender da turma. |
| F6-D17 | (H) Antes de descarregar há uma pré-visualização: linhas certas, erros que impedem e avisos. |
| F6-D18 | (H) Um código em falta é um erro, com a ligação para o preencher ali mesmo. |
| F6-D19 | (H) O que o eSchooling não aceita por ficheiro sai à parte, numa lista para tratar à mão. |
| F6-D20 | (T) Uma aula conjunta dá uma linha por turma. Uma substituição sai com o professor e a disciplina de quem a dá. |
| F6-D21 | (G) A direção pode exportar só o que mudou desde a última exportação: substituições, aulas movidas, criadas e removidas. |
| F6-D22 | (T) Se o modelo não permitir corrigir ou apagar aulas por ficheiro, as mudanças saem numa lista legível, para passar à mão. Confirmar com o modelo e com um teste real. |
| F6-D23 | (H) A direção marca a exportação como "importada no eSchooling". Serve para saber o que já lá está. |

### PDF (M32)

| ID | Decisão |
| :--- | :--- |
| F6-D24 | (H) A4 ao alto. Página 1: até 4 grelhas semanais. Página 2: informação. |
| F6-D25 | (H) Página 2 da turma: professor de cada disciplina, diretor de turma, diretor de curso, feriados e pausas com nome. |
| F6-D26 | (H) Cada PDF mostra a escola, a turma ou o professor, as datas, o número da revisão e a data. |
| F6-D27 | (H) Por omissão saem dois ficheiros, um com todas as turmas e outro com todos os professores. |
| F6-D28 | (H) Em alternativa, um PDF por turma e por professor, num ZIP. |
| F6-D29 | (T) Mais de 4 semanas repetem a página 1 para cada grupo de 4. |
| F6-D30 | (T) Os cargos aparecem no horário do professor. O módulo previsto não aparece. |
| F6-D31 | (H) O PDF usa o nome do edifício quando a escola tem mais do que um. |
| F6-D32 | (T) O PDF lê-se bem a preto e branco. A cor nunca é a única informação. |

### Fora do âmbito

Enviar os PDF por email. Publicação agendada. Ligação direta ao eSchooling. Guardar os ficheiros no servidor.

## Why the Behavior Exists

O eSchooling é o sistema oficial da escola. Sem o ficheiro, cada aula teria de ser escrita lá à mão: cerca de 700 por semana, ao ritmo atual.
A escola distribui hoje os horários em PDF, de 4 em 4 semanas.

## Components and Ownership

### Inventário

Medido em `44a6ba21`.

| Área | Ficheiros | O que muda |
| :--- | :--- | :--- |
| Proteção | `infrastructure/snapshot.py` (`_stability_window`, `_stability_protected_dates`), `domain/calendar.py` (`protected_grid_dates`), `infrastructure/progress.py`, `services/scheduler_fingerprint_service.py`, `grid_change_service.py`, `core/task_keys.py` | Período publicado na proteção |
| Quem vê o quê | `infrastructure/operations.py` (`week_schedule`), `services/public_timetable_service.py`, `endpoints/schedule.py` (`/me/horizon`, `/week`), `services/teacher_service.py` | Limite para quem não é da direção |
| Códigos | os campos da fase 1 (M07) | Só leitura e preenchimento na hora |
| Dados do PDF | `operations.py`, calendário, diretores da fase 3 | Só leitura |
| Interface | `pages/Schedules.jsx`, `MySchedules.jsx`, `PublicTimetable.jsx`, `Dashboard.jsx`, `features/schoolConfig/`, secção nova de exportação | Publicar e exportar |

Os caminhos `infrastructure/` e `domain/` são relativos a `backend/app/scheduler/`.

### Dependências novas autorizadas

`openpyxl` já existe desde a fase 1 e escreve o ficheiro do eSchooling.
Para o PDF, uma só biblioteca Python com licença permissiva, por exemplo `reportlab`. Não usar um browser no servidor: o plano atual não tem memória para isso.

## Data or Request Flow

1. A direção carrega em "Publicar próximas 4 semanas". O Cronos mostra as datas e o que falta resolver.
2. Confirma. Professores e link público passam a ver essas semanas.
3. Em "Exportar", escolhe eSchooling ou PDF. As datas já vêm preenchidas.
4. No eSchooling: pré-visualiza, corrige códigos, descarrega, importa lá e marca como importado.
5. Passadas 4 semanas, gera a atualização e repete. As aulas passadas já contam sozinhas (F1-D26).

## Contracts and Invariants

| ID | Invariante |
| :--- | :--- |
| F6-I01 | Com a opção ligada, quem não é da direção nunca recebe uma aula fora de um período publicado. O servidor aplica-o, não o ecrã. |
| F6-I02 | Uma geração nunca muda, cria ou tira uma aula de um período publicado. Mantêm-se as duas exceções de hoje: fecho da escola e recurso indisponível. |
| F6-I03 | Publicar não muda nenhuma aula. |
| F6-I04 | O ficheiro exportado tem exatamente as aulas que a grelha mostra nessas datas. |
| F6-I05 | Duas exportações das mesmas datas, sem mudanças entre elas, dão o mesmo conteúdo. |
| F6-I06 | Nenhuma linha sai com um código inventado ou vazio. |
| F6-I07 | Um conjunto de PDF sai completo ou não sai. |
| F6-I08 | Um texto que comece por `=`, `+`, `-` ou `@` sai no `.xlsx` como texto, nunca como fórmula. |

## States and Transitions

Semana: `planeada` -> `publicada` -> `passada`. `publicada` volta a `planeada` só antes de começar.
Exportação: `descarregada` -> `importada no eSchooling`, marcada pela direção.

## Failure Modes

| Situação | Comportamento |
| :--- | :--- |
| Sala ou disciplina sem código | Erro na pré-visualização; campo para o escrever ali |
| Aula sem professor com número de processo | Erro, com a ligação ao professor |
| Datas sem aulas | "Não há aulas nessas datas." Nenhum ficheiro |
| Turma em FCT todo o período | A grelha diz FCT; a turma não falta no PDF |
| Horário mudou durante a exportação | Usa a versão do início e mostra o número da revisão |

## Cenários de risco

| ID | Perigo | Cenário | Resultado exato |
| :--- | :--- | :--- | :--- |
| F6-R01 | Visibilidade | Professor pede pela API uma semana não publicada | Lista vazia e a data do fim do período; a direção vê as aulas |
| F6-R02 | Opção desligada | Escola atual | Tudo visível, como hoje |
| F6-R03 | Proteção | Publicar 4 semanas, mudar disponibilidades, gerar | As 4 semanas iguais, aula a aula |
| F6-R04 | Proteção e janela | Janela de 14 dias e período de 28 | 28 dias protegidos |
| F6-R05 | Sem buracos | Publicar um período com um dia de intervalo | Recusado, com a data certa |
| F6-R06 | Falta no período | Substituição numa semana publicada | O professor e o link veem-na logo |
| F6-R07 | Conta certa | Exportar 4 semanas de uma turma | Linhas = horas na grelha; conjuntas uma por turma |
| F6-R08 | Código em falta | Uma sala sem código | Pré-visualização com 1 erro; descarregar bloqueado |
| F6-R09 | Só mudanças | Exportar, mover 1 aula, criar 1, remover 1, exportar mudanças | Exatamente 3 mudanças |
| F6-R10 | Modelo | Comparar o ficheiro com o modelo oficial | Folhas, 2 linhas de cabeçalho e 13 colunas iguais |
| F6-R11 | Hora de verão | Período que atravessa 28 de março | A hora local mantém-se |
| F6-R12 | Semana partida | Período que começa à quarta | Segunda e terça vazias e assinaladas |
| F6-R13 | Feriado | Semana com feriado | O nome do feriado na grelha e na página 2 |
| F6-R14 | Tamanho | PDF de 36 turmas e 65 professores, 4 semanas | Duas páginas por entidade; tempo e memória registados |
| F6-R15 | Texto comprido | Disciplina com 60 caracteres | Sem texto cortado nem sobreposto |
| F6-R16 | Fórmula | Turma chamada `=1+1` | Texto no ficheiro |
| F6-R17 | Isolamento | Exportar com o identificador de outra escola | `404` |
| F6-R18 | Códigos | Exportar com turmas, disciplinas, salas e professores importados da DSD | Cada linha sai com os códigos guardados na importação |

## Divisão proposta

| PR | Conteúdo | Notas |
| :--- | :--- | :--- |
| 1 | Publicar por períodos (D01–D10) | `[MOTOR]` na proteção. O resto é leitura. |
| 2 | PDF (D11–D13, D24–D32) | Mostrar uma página de exemplo ao responsável antes de construir o resto |
| 3 | eSchooling (D14–D23) | Só com o modelo oficial |

Os PR 2 e 3 são independentes entre si.

## Coexistência

A decisão D06 do horário público, "qualquer semana do ano letivo", muda quando a opção está ligada. Atualizar esse spec.
O aviso dos 28 dias sem gerar (D25 do motor) mantém-se e combina com o ciclo de 4 semanas.

## Verification Procedure

Além da [aceitação comum](README.md#aceitação-de-cada-fase):

1. Publicar 4 semanas da escola piloto. Gerar uma atualização com mudanças e comparar as 4 semanas, aula a aula.
2. Exportar os PDF e abrir 3 turmas e 3 professores, no ecrã e impressos a preto e branco.
3. Com o modelo, exportar o período e pedir ao professor que o importe no eSchooling. É a única prova que conta.
4. Confirmar o ensaio 5 de HO-03.
5. Fazer um ciclo completo: decidir as faltas, gerar, publicar, exportar. Medir o tempo da direção.

Depois desta fase, o [fecho do programa](README.md#fecho-do-programa) faz-se numa conversa nova.

## Source Map

- `backend/app/scheduler/infrastructure/snapshot.py`, `operations.py`
- `backend/app/services/public_timetable_service.py`, `settings_service.py`
- `frontend/src/pages/Schedules.jsx`, `MySchedules.jsx`, `PublicTimetable.jsx`

## Related Documents

- [Fase 5 — Dia a dia da direção](PHASE_5_DAILY_OPERATIONS.md)
- [Programa](README.md)
