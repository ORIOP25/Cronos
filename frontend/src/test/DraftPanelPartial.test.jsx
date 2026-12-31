import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import DraftPanel from '../components/schedules/DraftPanel'
import { useScheduleDiff } from '../features/scheduling/data'

vi.mock('../features/scheduling/data', () => ({
  useScheduleDiff: vi.fn(),
}))

const baseProposal = {
  proposal_id: 42,
  status: 'PENDING',
  strategy: 'COMPLETE_GENERATION',
  is_stale: false,
  stale_reason: null,
  can_approve: true,
  warnings: [],
  metrics: {
    changed_lessons: 0,
    disruption_cost: 0,
    excess_days: 0,
    margin_days: 4,
  },
  quality_summary: {
    stop_reason: 'ROUND_LIMIT',
    objective_scope: 'ANNUAL',
    certified_stages: 2,
    total_stages: 5,
    claims_optimum: false,
    policy_version: 'baseline-v1',
  },
}

const partialProposal = {
  ...baseProposal,
  result_code: 'PARTIAL',
  unplaced_total_minutes: 180,
  incomplete_class_ids: [10, 11],
  extra_school_days_by_class: {
    10: 4,
    11: 2,
  },
  unplaced_modules: [
    {
      assignment_id: 1,
      teaching_unit_key: '10-1-1',
      class_id: 10,
      class_name: '10.º A',
      course_id: 1,
      subject_id: 1,
      subject_name: 'Matemática',
      teacher_id: 5,
      teacher_name: 'Ana Silva',
      module_id: 101,
      module_name: 'M1 Funções',
      unplaced_minutes: 120,
      cause_code: 'INSUFFICIENT_CLASS_TIME',
    },
    {
      assignment_id: 2,
      teaching_unit_key: '11-2-2',
      class_id: 11,
      class_name: '11.º B',
      course_id: 1,
      subject_id: 2,
      subject_name: 'Programação',
      teacher_id: 6,
      teacher_name: 'Bruno Costa',
      module_id: 102,
      module_name: 'M2 Estruturas',
      unplaced_minutes: 60,
      cause_code: 'INSUFFICIENT_CLASS_TIME',
    },
  ],
}

describe('DraftPanel partial proposals and deadline authorizations', () => {
  afterEach(cleanup)

  beforeEach(() => {
    useScheduleDiff.mockReturnValue({ data: undefined, isLoading: false })
  })

  it('keeps complete proposals identical with Resultado completo and Aprovar', () => {
    render(
      <DraftPanel
        draft={{ ...baseProposal, result_code: 'COMPLETE', unplaced_total_minutes: 0, unplaced_modules: [] }}
        onApprove={vi.fn()}
        onReject={vi.fn()}
      />,
    )

    expect(screen.getByText('Resultado completo')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Aprovar' })).toBeInTheDocument()
    expect(screen.queryByTestId('partial-proposal-summary')).toBeNull()
    expect(screen.queryByTestId('deadline-authorizations-list')).toBeNull()
  })

  it('shows partial badge, unplaced hours, enriched causes, extra days, and explicit approval label', () => {
    const onAuthorizeClasses = vi.fn()
    render(
      <DraftPanel
        draft={partialProposal}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        onAuthorizeClasses={onAuthorizeClasses}
      />,
    )

    expect(screen.getByText('Horário com horas por colocar')).toBeInTheDocument()
    expect(screen.queryByText('Resultado completo')).toBeNull()

    const summary = screen.getByTestId('partial-proposal-summary')
    expect(summary).toHaveTextContent('3 h')
    expect(summary).toHaveTextContent('2')
    expect(summary).toHaveTextContent('10.º A')
    expect(summary).toHaveTextContent('Matemática')
    expect(summary).toHaveTextContent('M1 Funções')
    expect(summary).toHaveTextContent('4 dias letivos extra')
    expect(summary).toHaveTextContent('11.º B')
    expect(summary).toHaveTextContent('Programação')
    expect(summary).toHaveTextContent('M2 Estruturas')
    expect(summary).toHaveTextContent('2 dias letivos extra')

    const approveButton = screen.getByRole('button', { name: 'Aprovar com 3 h por colocar' })
    expect(approveButton).toBeEnabled()

    fireEvent.click(screen.getByTestId('authorize-class-10'))
    expect(onAuthorizeClasses).toHaveBeenCalledWith([10])

    const bulkButton = screen.getByTestId('authorize-all-missing-classes')
    expect(bulkButton).toHaveTextContent('Autorizar todas as turmas em falta')
    fireEvent.click(bulkButton)
    expect(onAuthorizeClasses).toHaveBeenLastCalledWith([10, 11])
  })

  it('renders teacher shortage and joint causes clearly without showing bulk button for fewer than two class-time deficits', () => {
    render(
      <DraftPanel
        draft={{
          ...baseProposal,
          result_code: 'PARTIAL',
          unplaced_total_minutes: 150,
          incomplete_class_ids: [10, 12],
          extra_school_days_by_class: { 10: 3 },
          unplaced_modules: [
            {
              assignment_id: 1,
              teaching_unit_key: '10-1-1',
              class_id: 10,
              class_name: '10.º A',
              course_id: 1,
              subject_id: 1,
              subject_name: 'Matemática',
              teacher_id: 5,
              teacher_name: 'Ana Silva',
              module_id: 101,
              module_name: 'M1',
              unplaced_minutes: 60,
              cause_code: 'INSUFFICIENT_CLASS_TIME',
            },
            {
              assignment_id: 2,
              teaching_unit_key: '12-3-3',
              class_id: 12,
              class_name: '12.º C',
              course_id: 2,
              subject_id: 3,
              subject_name: 'Física',
              teacher_id: 7,
              teacher_name: 'Carla Mendes',
              module_id: 103,
              module_name: 'M3 Mecânica',
              unplaced_minutes: 90,
              cause_code: 'INSUFFICIENT_TEACHER_TIME',
            },
          ],
        }}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        onAuthorizeClasses={vi.fn()}
      />,
    )

    const summary = screen.getByTestId('partial-proposal-summary')
    expect(summary).toHaveTextContent('Carla Mendes')
    expect(summary).toHaveTextContent('12.º C')
    expect(summary).toHaveTextContent('1 h 30 min')
    expect(summary).toHaveTextContent('Física')
    expect(summary).toHaveTextContent('M3 Mecânica')
    expect(screen.queryByTestId('authorize-all-missing-classes')).toBeNull()
  })

  it('shows active deadline authorizations, stale notice when proposal is pending, and revoke button', () => {
    const onRevokeAuthorization = vi.fn()
    render(
      <DraftPanel
        draft={partialProposal}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        deadlineAuthorizations={[
          {
            id: 1,
            school_year_id: 1,
            class_id: 10,
            class_name: '10.º A',
            authorized_by_membership_id: 2,
            authorized_by_name: 'Diretor Pedro',
            authorized_at: '2026-03-10T14:30:00Z',
          },
        ]}
        onAuthorizeClasses={vi.fn()}
        onRevokeAuthorization={onRevokeAuthorization}
      />,
    )

    expect(screen.queryByTestId('authorize-class-10')).toBeNull()
    expect(screen.queryByTestId('authorize-all-missing-classes')).toBeNull()

    const authList = screen.getByTestId('deadline-authorizations-list')
    expect(authList).toHaveTextContent('10.º A')
    expect(authList).toHaveTextContent('Diretor Pedro')
    expect(authList).toHaveTextContent(/invalida a proposta pendente/i)

    fireEvent.click(screen.getByTestId('revoke-authorization-10'))
    expect(onRevokeAuthorization).toHaveBeenCalledWith(10)
  })

  it('renders joint no-common-time and fallback causes in plain Portuguese and hides actions when allowAuthorize is false', () => {
    render(
      <DraftPanel
        draft={{
          ...baseProposal,
          result_code: 'PARTIAL',
          unplaced_total_minutes: 90,
          incomplete_class_ids: [10],
          extra_school_days_by_class: { 10: 1 },
          unplaced_modules: [
            {
              assignment_id: 1,
              teaching_unit_key: '10-1-1',
              class_id: 10,
              class_name: '10.º A',
              subject_name: 'Matemática',
              module_name: 'M1',
              unplaced_minutes: 30,
              cause_code: 'INSUFFICIENT_CLASS_TIME',
            },
            {
              assignment_id: 2,
              teaching_unit_key: '10-2-2',
              class_id: 10,
              class_name: '10.º A',
              subject_name: 'Inglês',
              module_name: 'M2',
              unplaced_minutes: 30,
              cause_code: 'JOINT_NO_COMMON_TIME',
            },
            {
              assignment_id: 3,
              teaching_unit_key: '10-3-3',
              class_id: 10,
              class_name: '10.º A',
              subject_name: 'Física',
              module_name: 'M3',
              unplaced_minutes: 30,
              cause_code: 'UNEXPECTED_CAUSE',
            },
          ],
        }}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        allowAuthorize={false}
        onAuthorizeClasses={vi.fn()}
      />,
    )

    const summary = screen.getByTestId('partial-proposal-summary')
    expect(summary).toHaveTextContent('1 dia letivo extra')
    expect(summary).toHaveTextContent(/aula conjunta de Inglês da turma 10\.º A não tem horas livres em comum/i)
    expect(summary).toHaveTextContent(/10\.º A · Física \(M3\): 30 min por colocar/i)
    expect(summary.textContent.match(/Física \(M3\)/g)).toHaveLength(1)
    expect(screen.queryByTestId('authorize-class-10')).toBeNull()
  })

  it('groups joint unplaced rows without duplicating duration and supports multi-module items', () => {
    render(
      <DraftPanel
        draft={{
          ...baseProposal,
          result_code: 'PARTIAL',
          unplaced_total_minutes: 180,
          incomplete_class_ids: [10, 11],
          extra_school_days_by_class: { 10: 2, 11: 2 },
          unplaced_modules: [
            {
              assignment_id: 1,
              teaching_unit_key: 'joint-5',
              class_id: 10,
              class_name: '10.º A',
              subject_name: 'Educação Física',
              module_name: 'M1 Atletismo',
              unplaced_minutes: 60,
              cause_code: 'JOINT_NO_COMMON_TIME',
            },
            {
              assignment_id: 2,
              teaching_unit_key: 'joint-5',
              class_id: 11,
              class_name: '11.º B',
              subject_name: 'Educação Física',
              module_name: 'M1 Atletismo',
              unplaced_minutes: 60,
              cause_code: 'JOINT_NO_COMMON_TIME',
            },
            {
              assignment_id: 3,
              teaching_unit_key: '10-2',
              class_id: 10,
              class_name: '10.º A',
              subject_name: 'Matemática',
              module_name: 'M2 Geometria',
              unplaced_minutes: 60,
              cause_code: 'INSUFFICIENT_CLASS_TIME',
            },
            {
              assignment_id: 4,
              teaching_unit_key: '10-2',
              class_id: 10,
              class_name: '10.º A',
              subject_name: 'Matemática',
              module_name: 'M3 Álgebra',
              unplaced_minutes: 60,
              cause_code: 'INSUFFICIENT_CLASS_TIME',
            },
          ],
        }}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        onAuthorizeClasses={vi.fn()}
      />,
    )

    const summary = screen.getByTestId('partial-proposal-summary')
    expect(summary).toHaveTextContent(/10\.º A, 11\.º B/)
    expect(summary).toHaveTextContent(/não têm horas livres em comum para Educação Física \(1 h por colocar\)/i)
    expect(summary.textContent.match(/Educação Física \(M1 Atletismo\)/g)).toHaveLength(1)
    expect(summary).toHaveTextContent(/Matemática \(M2 Geometria\), Matemática \(M3 Álgebra\)/)
    expect(summary).toHaveTextContent(/A turma 10\.º A precisa de mais 2 h/)
  })

  it('keeps distinct rows for different module_ids sharing a teaching_unit_key in otherCauses', () => {
    render(
      <DraftPanel
        draft={{
          ...baseProposal,
          result_code: 'PARTIAL',
          unplaced_total_minutes: 120,
          incomplete_class_ids: [10],
          unplaced_modules: [
            {
              assignment_id: 1,
              teaching_unit_key: 'tu-shared',
              class_id: 10,
              class_name: '10.º A',
              subject_name: 'Português',
              teacher_name: 'Carla Mendes',
              module_id: 201,
              module_name: 'M1 Oralidade',
              unplaced_minutes: 60,
              cause_code: 'INSUFFICIENT_TEACHER_TIME',
            },
            {
              assignment_id: 1,
              teaching_unit_key: 'tu-shared',
              class_id: 10,
              class_name: '10.º A',
              subject_name: 'Português',
              teacher_name: 'Carla Mendes',
              module_id: 202,
              module_name: 'M2 Escrita',
              unplaced_minutes: 60,
              cause_code: 'INSUFFICIENT_TEACHER_TIME',
            },
          ],
        }}
        onApprove={vi.fn()}
        onReject={vi.fn()}
      />,
    )

    const summary = screen.getByTestId('partial-proposal-summary')
    expect(summary).toHaveTextContent('Português (M1 Oralidade)')
    expect(summary).toHaveTextContent('Português (M2 Escrita)')
  })

  it('ignores null or non-positive class_id instead of rendering a phantom Turma 0 button', () => {
    render(
      <DraftPanel
        draft={{
          ...baseProposal,
          result_code: 'PARTIAL',
          unplaced_total_minutes: 60,
          incomplete_class_ids: [],
          unplaced_modules: [
            {
              assignment_id: 1,
              teaching_unit_key: 'null-class',
              class_id: null,
              class_name: null,
              subject_name: 'Matemática',
              module_name: 'M1',
              unplaced_minutes: 60,
              cause_code: 'INSUFFICIENT_CLASS_TIME',
            },
          ],
        }}
        deadlineAuthorizations={[{ class_id: null, class_name: null }]}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        onAuthorizeClasses={vi.fn()}
      />,
    )

    expect(screen.queryByTestId('authorize-class-0')).toBeNull()
    expect(screen.queryByText(/Turma 0/)).toBeNull()
    expect(screen.queryByTestId('deadline-authorizations-list')).toBeNull()
    expect(screen.queryByText(/Turma null/)).toBeNull()
  })

  it('renders plain Portuguese messages for INSUFFICIENT_INTERSECTION and TEACHER_PRESENCE_RULES', () => {
    render(
      <DraftPanel
        draft={{
          ...baseProposal,
          result_code: 'PARTIAL',
          unplaced_total_minutes: 120,
          incomplete_class_ids: [10],
          unplaced_modules: [
            {
              assignment_id: 1,
              teaching_unit_key: 'u-1',
              class_id: 10,
              class_name: '10.º A',
              subject_name: 'Português',
              module_name: 'M1',
              teacher_name: 'João Lima',
              unplaced_minutes: 60,
              cause_code: 'INSUFFICIENT_INTERSECTION',
            },
            {
              assignment_id: 2,
              teaching_unit_key: 'u-2',
              class_id: 10,
              class_name: '10.º A',
              subject_name: 'História',
              module_name: 'M2',
              teacher_name: 'Maria Dias',
              unplaced_minutes: 60,
              cause_code: 'TEACHER_PRESENCE_RULES',
            },
          ],
        }}
        onApprove={vi.fn()}
        onReject={vi.fn()}
      />,
    )

    const summary = screen.getByTestId('partial-proposal-summary')
    expect(summary).toHaveTextContent(/João Lima/i)
    expect(summary).toHaveTextContent(/horas livres em comum/i)
    expect(summary).toHaveTextContent(/regras de presença.*Maria Dias/i)
  })

  it('explains hours left unplaced because the teacher is inactive', () => {
    render(
      <DraftPanel
        draft={{
          ...baseProposal,
          result_code: 'PARTIAL',
          unplaced_total_minutes: 60,
          incomplete_class_ids: [10],
          unplaced_modules: [
            {
              assignment_id: 1,
              teaching_unit_key: 'u-1',
              class_id: 10,
              class_name: '10.º A',
              subject_name: 'Português',
              module_name: 'M1',
              teacher_name: 'João Lima',
              unplaced_minutes: 60,
              cause_code: 'MODULE_WITHOUT_ACTIVE_TEACHER',
            },
          ],
        }}
        onApprove={vi.fn()}
        onReject={vi.fn()}
      />,
    )

    const summary = screen.getByTestId('partial-proposal-summary')
    expect(summary).toHaveTextContent(/João Lima está inativo/i)
    expect(summary).toHaveTextContent(/10\.º A/)
    expect(summary).toHaveTextContent(/1 h por colocar/i)
  })
})

describe('DraftPanel class hour rules (Phase 4 S8)', () => {
  beforeEach(() => {
    useScheduleDiff.mockReturnValue({ data: undefined, isLoading: false })
  })

  const unplaced = (cause_code, index, extra = {}) => ({
    assignment_id: index,
    class_id: 7,
    class_name: '10A',
    subject_name: 'Matemática',
    module_id: index,
    module_name: `M${index}`,
    unplaced_minutes: 60,
    cause_code,
    ...extra,
  })

  const renderDraft = (draft, props = {}) => render(
    <DraftPanel draft={{ ...baseProposal, ...draft }} onApprove={vi.fn()} onReject={vi.fn()} {...props} />,
  )

  it('explains each new cause and shows the rule or room detail', () => {
    const causes = [
      ['CLASS_HOUR_LIMIT', /Limite de horas da turma: a turma 10A tem 1 h por colocar\. Pode aumentar o máximo em Configuração, «Horas das turmas»\./],
      ['SHORT_DAY', /Dia curto: a turma 10A tem 1 h por colocar para não ficar com um dia curto\. Reveja os mínimos em Configuração, «Horas das turmas»\./],
      ['CLASS_LUNCH', /Almoço da turma: a turma 10A tem 1 h por colocar\. Reveja os turnos de almoço em Configuração, «Horas das turmas»\./],
      ['BLOCK_SHAPE', /Duração das aulas: a turma 10A tem 1 h por colocar\./],
      ['SCHOOL_RULE', /Regra da escola: a turma 10A tem 1 h por colocar\./],
      ['ROOM_RULE', /Regra de sala: a turma 10A tem 1 h por colocar\./],
      ['ROOM_TOO_SMALL', /Sala pequena: a turma 10A tem 1 h por colocar\./],
    ]
    renderDraft({
      result_code: 'PARTIAL',
      unplaced_total_minutes: 420,
      unplaced_modules: causes.map(([code], index) => unplaced(code, index + 1,
        code === 'SCHOOL_RULE' ? { cause_detail: 'Sem aulas à sexta à tarde.' } : {})),
    })

    const summary = screen.getByTestId('partial-proposal-summary')
    for (const [, text] of causes) expect(summary).toHaveTextContent(text)
    expect(summary).toHaveTextContent('Sem aulas à sexta à tarde.')
  })

  it('names the cause of a lesson removed by hand', () => {
    renderDraft({
      result_code: 'PARTIAL',
      unplaced_total_minutes: 60,
      unplaced_modules: [unplaced('REMOVED_BY_HAND', 1)],
    })

    expect(screen.getByTestId('partial-proposal-summary'))
      .toHaveTextContent('Aula removida à mão: a turma 10A tem 1 h por colocar.')
  })

  it('lists the accepted exceptions and the rules that were not met', () => {
    renderDraft(
      {
        exceptions: [
          { kind: 'SHORT_DAY', class_id: 7, day: '2027-01-15', minutes: 120 },
          { kind: 'SHORT_DAY', class_id: 8, day: '2027-01-18', minutes: 60 },
          { kind: 'SWAP_GAP', class_id: 7, day: '2027-01-20', minutes: 60 },
        ],
        rule_shortfalls: [{ rule_id: 3, sentence: 'A turma 10A tem aulas à sexta.', missing_minutes: 90 }],
      },
      { classes: [{ id: 7, name: '10A' }] },
    )

    const exceptions = screen.getByTestId('proposal-exceptions')
    expect(exceptions).not.toHaveAttribute('open')
    expect(exceptions).toHaveTextContent('Exceções (3)')
    expect(within(exceptions).queryAllByRole('listitem', { hidden: true })).toHaveLength(0)
    expect(within(exceptions).queryByText(/10A · 15\/01\/2027/)).not.toBeInTheDocument()
    expect(screen.queryByRole('region', { name: 'Exceções' })).not.toBeInTheDocument()
    fireEvent.click(within(exceptions).getByText('Exceções (3)'))
    expect(exceptions).toHaveTextContent('10A · 15/01/2027 · Dia curto: 2 horas')
    expect(exceptions).toHaveTextContent('Turma 8 · 18/01/2027 · Dia curto: 1 hora')
    expect(exceptions).toHaveTextContent('10A · 20/01/2027 · Tempo livre aberto por uma troca de dia: 1 hora')
    expect(screen.getByRole('region', { name: 'Exceções' })).toHaveAttribute('tabindex', '0')
    const rules = screen.getByTestId('proposal-rule-shortfalls')
    expect(rules).not.toHaveAttribute('open')
    expect(rules).toHaveTextContent('Regras não cumpridas (1)')
    expect(within(rules).queryAllByRole('listitem', { hidden: true })).toHaveLength(0)
    expect(rules).not.toHaveTextContent('O horário é válido na mesma.')
    fireEvent.click(within(rules).getByText('Regras não cumpridas (1)'))
    expect(rules).toHaveTextContent('A turma 10A tem aulas à sexta. Faltam 1 h 30 min.')
    expect(rules).toHaveTextContent('O horário é válido na mesma.')
  })

  it('ends each rule sentence and agrees the missing hours', () => {
    renderDraft({
      rule_shortfalls: [
        { rule_id: 3, sentence: 'Ana Silva tem exatamente 12 horas por semana', missing_minutes: 60 },
        { rule_id: 4, sentence: 'Rui Costa tem no mínimo 3 horas por semana', missing_minutes: 120 },
      ],
    })

    const rules = screen.getByTestId('proposal-rule-shortfalls')
    fireEvent.click(within(rules).getByText('Regras não cumpridas (2)'))
    const rows = within(rules).getAllByRole('listitem')
    expect(rows.map((row) => row.textContent)).toEqual([
      'Ana Silva tem exatamente 12 horas por semana. Falta 1 hora.',
      'Rui Costa tem no mínimo 3 horas por semana. Faltam 2 horas.',
    ])
  })

  it('says each short lesson block in its own sentence', () => {
    renderDraft(
      {
        exceptions: [
          { kind: 'SHORT_BLOCK', class_id: 7, day: '2027-03-12', minutes: 60, subject_name: 'Torno' },
          { kind: 'SHORT_BLOCK', class_id: 7, day: '2027-03-15', minutes: 120 },
          { kind: 'ANOTHER_KIND', class_id: 7, day: '2027-03-16', minutes: 60 },
        ],
      },
      { classes: [{ id: 7, name: '10.º A' }] },
    )

    const exceptions = screen.getByTestId('proposal-exceptions')
    fireEvent.click(within(exceptions).getByText('Exceções (3)'))
    const rows = within(exceptions).getAllByRole('listitem')
    expect(rows.map((row) => row.textContent)).toEqual([
      '10.º A, 12 de março: 1 hora seguida de Torno, menos do que o mínimo do bloco',
      '10.º A, 15 de março: 2 horas seguidas, menos do que o mínimo do bloco',
      '10.º A · 16/03/2027 · Exceção: 1 hora',
    ])
  })

  it('hides both parts when there is nothing to show', () => {
    renderDraft({ exceptions: [], rule_shortfalls: [] })

    expect(screen.queryByTestId('proposal-exceptions')).not.toBeInTheDocument()
    expect(screen.queryByTestId('proposal-rule-shortfalls')).not.toBeInTheDocument()
  })
})

describe('DraftPanel long lists (Phase: progressive disclosure)', () => {
  beforeEach(() => {
    useScheduleDiff.mockReturnValue({ data: undefined, isLoading: false })
  })

  const renderDraft = (draft, props = {}) => render(
    <DraftPanel draft={{ ...baseProposal, ...draft }} onApprove={vi.fn()} onReject={vi.fn()} {...props} />,
  )

  it('caps class-time groups at 50 while the summary and authorize-all still cover every class', () => {
    const onAuthorizeClasses = vi.fn()
    const classIds = Array.from({ length: 60 }, (_, index) => index + 1)
    const unplacedModules = classIds.map((classId) => ({
      assignment_id: classId,
      teaching_unit_key: `${classId}-1-1`,
      class_id: classId,
      class_name: `10.º T${classId}`,
      subject_name: 'Matemática',
      module_id: 100 + classId,
      module_name: 'M1',
      unplaced_minutes: 60,
      cause_code: 'INSUFFICIENT_CLASS_TIME',
    }))

    renderDraft(
      {
        result_code: 'PARTIAL',
        unplaced_total_minutes: 3600,
        incomplete_class_ids: classIds,
        unplaced_modules: unplacedModules,
      },
      { onAuthorizeClasses },
    )

    const summary = screen.getByTestId('partial-proposal-summary')
    expect(summary).toHaveTextContent('Ficaram 60 h por colocar em 60 turmas.')
    expect(within(summary).getAllByText(/precisa de mais/)).toHaveLength(50)
    expect(within(summary).queryByText('10.º T60')).not.toBeInTheDocument()
    expect(within(summary).queryByTestId('authorize-class-60')).not.toBeInTheDocument()

    fireEvent.click(screen.getByTestId('authorize-all-missing-classes'))
    expect(onAuthorizeClasses).toHaveBeenCalledWith(classIds)

    const more = screen.getByRole('button', { name: 'Mostrar mais turmas com horas por colocar' })
    expect(more).toHaveTextContent('Mostrar mais')
    fireEvent.click(more)

    expect(within(summary).getAllByText(/precisa de mais/)).toHaveLength(60)
    expect(within(summary).getByTestId('authorize-class-60')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Mostrar mais turmas com horas por colocar' })).not.toBeInTheDocument()
  })

  it('caps other causes at 50 and reveals the rest on request', () => {
    const unplacedModules = Array.from({ length: 55 }, (_, index) => ({
      assignment_id: index + 1,
      teaching_unit_key: `unit-${index + 1}`,
      class_id: 10,
      class_name: '10.º A',
      subject_name: 'Matemática',
      teacher_name: `Professor ${index + 1}`,
      module_id: 200 + index,
      module_name: 'M1',
      unplaced_minutes: 60,
      cause_code: 'INSUFFICIENT_TEACHER_TIME',
    }))

    renderDraft({
      result_code: 'PARTIAL',
      unplaced_total_minutes: 3300,
      incomplete_class_ids: [10],
      unplaced_modules: unplacedModules,
    })

    const summary = screen.getByTestId('partial-proposal-summary')
    expect(within(summary).getAllByText(/não tem horas livres suficientes/)).toHaveLength(50)
    expect(within(summary).queryByText(/Professor 55/)).not.toBeInTheDocument()

    const more = screen.getByRole('button', { name: 'Mostrar mais causas' })
    expect(more).toHaveTextContent('Mostrar mais')
    fireEvent.click(more)

    expect(within(summary).getAllByText(/não tem horas livres suficientes/)).toHaveLength(55)
    expect(within(summary).getByText(/Professor 55/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Mostrar mais causas' })).not.toBeInTheDocument()
  })

  it('caps exceptions and rule shortfalls at 50 rows while the summary counts stay complete', () => {
    const exceptions = Array.from({ length: 55 }, (_, index) => ({
      kind: 'SHORT_DAY',
      class_id: 7,
      day: `2027-01-${String((index % 28) + 1).padStart(2, '0')}`,
      minutes: 60,
    }))
    const ruleShortfalls = Array.from({ length: 55 }, (_, index) => ({
      rule_id: index + 1,
      sentence: `Regra ${index + 1}`,
      missing_minutes: 60,
    }))
    renderDraft(
      { exceptions, rule_shortfalls: ruleShortfalls },
      { classes: [{ id: 7, name: '10A' }] },
    )

    const exceptionsDetails = screen.getByTestId('proposal-exceptions')
    expect(exceptionsDetails).toHaveTextContent('Exceções (55)')
    expect(within(exceptionsDetails).queryAllByRole('listitem', { hidden: true })).toHaveLength(0)
    expect(within(exceptionsDetails).queryByRole('region', { name: 'Exceções' })).not.toBeInTheDocument()
    fireEvent.click(within(exceptionsDetails).getByText('Exceções (55)'))
    expect(within(exceptionsDetails).getAllByRole('listitem')).toHaveLength(50)
    const moreExceptions = within(exceptionsDetails).getByRole('button', { name: 'Mostrar mais exceções' })
    expect(moreExceptions).toHaveTextContent('Mostrar mais')
    fireEvent.click(moreExceptions)
    expect(within(exceptionsDetails).getAllByRole('listitem')).toHaveLength(55)
    expect(within(exceptionsDetails).queryByRole('button', { name: 'Mostrar mais exceções' })).not.toBeInTheDocument()

    const rulesDetails = screen.getByTestId('proposal-rule-shortfalls')
    expect(rulesDetails).toHaveTextContent('Regras não cumpridas (55)')
    expect(within(rulesDetails).queryAllByRole('listitem', { hidden: true })).toHaveLength(0)
    expect(within(rulesDetails).queryByText('Regra 1. Falta 1 hora.')).not.toBeInTheDocument()
    fireEvent.click(within(rulesDetails).getByText('Regras não cumpridas (55)'))
    expect(within(rulesDetails).getAllByRole('listitem')).toHaveLength(50)
    const moreRules = within(rulesDetails).getByRole('button', { name: 'Mostrar mais regras não cumpridas' })
    expect(moreRules).toHaveTextContent('Mostrar mais')
    fireEvent.click(moreRules)
    expect(within(rulesDetails).getAllByRole('listitem')).toHaveLength(55)
    expect(within(rulesDetails).getByText('Regra 55. Falta 1 hora.')).toBeInTheDocument()
    expect(within(rulesDetails).queryByRole('button', { name: 'Mostrar mais regras não cumpridas' })).not.toBeInTheDocument()
  })
})
