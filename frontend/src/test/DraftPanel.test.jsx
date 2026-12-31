import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import DraftPanel from '../components/schedules/DraftPanel'
import { useScheduleDiff } from '../features/scheduling/data'

vi.mock('../features/scheduling/data', () => ({
  useScheduleDiff: vi.fn(),
}))

const proposal = {
  proposal_id: 42,
  status: 'PENDING',
  strategy: 'ADAPTIVE_RECOVERY',
  is_stale: false,
  stale_reason: null,
  can_approve: true,
  warnings: [],
  metrics: {
    changed_lessons: 3,
    disruption_cost: 14,
    excess_days: 0,
    margin_days: 6,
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

const diff = {
  is_first_generation: false,
  physical: [
    { change_type: 'ADDED', lesson_id: 1, class_id: 7, subject_id: 9, before: null, after: { date: '2025-09-23' } },
  ],
  modular: [],
  counts: { added: 1, moved: 0, removed: 0, room_changed: 0, modular_updates: 0 },
  total_changes: 1,
}

describe('DraftPanel', () => {
  afterEach(cleanup)

  beforeEach(() => {
    useScheduleDiff.mockImplementation((_proposalId, enabled) => ({
      data: enabled ? diff : undefined,
      isLoading: false,
    }))
  })

  it('names the subject and the day of a lesson with no hours left', () => {
    render(<DraftPanel draft={{ ...proposal, exceptions: [{ kind: 'EXTRA_LESSON', class_id: 7, day: '2026-09-15', minutes: 60, subject_name: 'Inglês' }] }} onApprove={vi.fn()} onReject={vi.fn()} />)

    fireEvent.click(screen.getByText('Exceções (1)'))
    expect(screen.getByTestId('proposal-exceptions')).toHaveTextContent(
      /Turma 7, .*15.*: 1 hora a mais de Inglês, as horas da disciplina já estão todas ocupadas\. A aula mantém-se/,
    )
  })

  it('keeps priority analysis collapsed while warnings and approval controls remain visible', () => {
    render(<DraftPanel draft={{ ...proposal, metrics: { ...proposal.metrics, excess_days: 2, priorities_followed: false, priority_summary: { proposal: { teacher_gaps: 60 } } } }} onApprove={vi.fn()} onReject={vi.fn()} />)
    const summary = screen.getByText('Análise das prioridades')
    expect(summary.closest('details')).not.toHaveAttribute('open')
    expect(screen.queryByTestId('priority-summary')).not.toBeInTheDocument()
    expect(screen.queryByRole('table', { name: 'Resumo das prioridades do horário' })).not.toBeInTheDocument()
    expect(screen.getByTestId('priority-fallback-warning')).toBeVisible()
    expect(screen.getByTestId('deadline-excess-warning')).toBeVisible()
    expect(screen.getByTestId('quality-certification')).toBeVisible()
    expect(screen.getByRole('button', { name: 'Aprovar' })).toBeEnabled()
    expect(screen.getByRole('button', { name: 'Rejeitar' })).toBeEnabled()
    fireEvent.click(summary)
    expect(screen.getByRole('table', { name: 'Resumo das prioridades do horário' })).toBeVisible()
    fireEvent.click(summary)
    expect(summary.closest('details')).not.toHaveAttribute('open')
    expect(screen.getByTestId('priority-summary')).not.toBeVisible()
    expect(screen.getByRole('table', { name: 'Resumo das prioridades do horário', hidden: true })).not.toBeVisible()
  })

  it('shows the warning about past lessons without credit once, with the count', () => {
    const warnings = ['PAST_LESSON_WITHOUT_CREDIT', 'PAST_LESSON_WITHOUT_CREDIT', 'PAST_LESSON_WITHOUT_CREDIT']
    render(<DraftPanel draft={{ ...proposal, warnings }} onApprove={vi.fn()} onReject={vi.fn()} />)

    expect(screen.getAllByText(/aulas passadas sem registo/i)).toHaveLength(1)
    expect(screen.getByText('3 aulas passadas sem registo ficaram no histórico e não contam horas.')).toBeInTheDocument()
  })

  it('uses the singular for a single past lesson without credit', () => {
    render(<DraftPanel draft={{ ...proposal, warnings: ['PAST_LESSON_WITHOUT_CREDIT'] }} onApprove={vi.fn()} onReject={vi.fn()} />)

    expect(screen.getByText('Uma aula passada sem registo ficou no histórico e não conta horas.')).toBeInTheDocument()
  })

  it('renders the proposal summary without fetching the diff detail', () => {
    const onApprove = vi.fn()
    render(
      <DraftPanel
        draft={proposal}
        onApprove={onApprove}
        onReject={vi.fn()}
        isApproving={false}
        isRejecting={false}
      />
    )

    expect(screen.getByText('Proposta pendente')).toBeInTheDocument()
    expect(screen.getByText('Atualização do horário')).toBeInTheDocument()
    expect(screen.getByText('3')).toBeInTheDocument()
    expect(useScheduleDiff).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: 'Aprovar' }))
    expect(onApprove).toHaveBeenCalledWith(42)
  })

  it('loads detailed changes only when requested', () => {
    render(
      <DraftPanel
        draft={proposal}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        isApproving={false}
        isRejecting={false}
      />
    )

    expect(useScheduleDiff).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: 'Ver alterações' }))

    expect(useScheduleDiff).toHaveBeenLastCalledWith(42, true, 50)
    expect(screen.getByText('Adicionado: 1')).toBeInTheDocument()
  })

  it('blocks approval for a stale proposal and explains why', () => {
    render(
      <DraftPanel
        draft={{ ...proposal, is_stale: true, stale_reason: 'REVISIONS_CHANGED', can_approve: false }}
        onApprove={vi.fn()}
        onReject={vi.fn()}
      />
    )

    expect(screen.getByTestId('stale-proposal-warning')).toHaveTextContent(/alterações mais recentes/i)
    expect(screen.getByRole('button', { name: 'Aprovar' })).toBeDisabled()
  })

  it('shows the certified quality scope without claiming a global optimum', () => {
    render(
      <DraftPanel
        draft={proposal}
        onApprove={vi.fn()}
        onReject={vi.fn()}
      />
    )
    expect(screen.getByTestId('quality-certification')).toHaveTextContent(
      /Qualidade certificada em 2 de 5 etapas/i
    )
  })

  it('shows the certified optimum only when every stage is proven', () => {
    render(
      <DraftPanel
        draft={{
          ...proposal,
          quality_summary: { ...proposal.quality_summary, certified_stages: 5, claims_optimum: true },
        }}
        onApprove={vi.fn()}
        onReject={vi.fn()}
      />
    )
    expect(screen.getByTestId('quality-certification')).toHaveTextContent(
      /Qualidade certificada dentro do âmbito calculado/i
    )
  })

  it('keeps the preference-excess alert visible while it exists', () => {
    render(
      <DraftPanel
        draft={{ ...proposal, metrics: { ...proposal.metrics, excess_days: 2 } }}
        onApprove={vi.fn()}
        onReject={vi.fn()}
      />
    )
    expect(screen.getByTestId('deadline-excess-warning')).toHaveTextContent(
      /depois da data preferencial/i
    )
  })

  it('lists the changes of group lessons, also when nothing else changed', () => {
    useScheduleDiff.mockImplementation(() => ({
      data: {
        ...diff,
        physical: [],
        groups: [
          { change_type: 'MOVED', group_id: 3, group_name: 'Alemão', before: { date: '2025-09-23' }, after: { date: '2025-09-24' } },
          { change_type: 'REMOVED', group_id: 4, group_name: null, before: { date: '2025-09-25' }, after: null },
        ],
        counts: { added: 0, moved: 0, removed: 0, room_changed: 0, modular_updates: 0, group_changes: 2 },
      },
      isLoading: false,
    }))

    render(<DraftPanel draft={proposal} onApprove={vi.fn()} onReject={vi.fn()} />)
    fireEvent.click(screen.getByRole('button', { name: 'Ver alterações' }))

    expect(screen.getByText('Aulas de grupo: 2')).toBeInTheDocument()
    expect(screen.getByText('Movido').parentElement).toHaveTextContent('Movido · Aula de grupo Alemão · 23/09/2025 → 24/09/2025')
    expect(screen.getByText('Removido').parentElement).toHaveTextContent('Removido · Aula de grupo')
  })

  it('asks for 50 rows, then 50 more with Mostrar mais, and stops when all rows are visible', () => {
    const physical = Array.from({ length: 55 }, (_, index) => ({
      change_type: 'ADDED',
      lesson_id: index + 1,
      class_id: 7 + index,
      subject_id: 9 + index,
      before: null,
      after: { date: '2025-09-23' },
    }))
    useScheduleDiff.mockImplementation((_proposalId, _enabled, limit) => ({
      data: {
        ...diff,
        physical: physical.slice(0, limit),
        counts: { added: 55, moved: 0, removed: 0, room_changed: 0, modular_updates: 0 },
        total_changes: 55,
      },
      isLoading: false,
    }))

    render(<DraftPanel draft={proposal} onApprove={vi.fn()} onReject={vi.fn()} />)
    fireEvent.click(screen.getByRole('button', { name: 'Ver alterações' }))
    expect(useScheduleDiff).toHaveBeenLastCalledWith(42, true, 50)

    expect(screen.getByText('Adicionado: 55')).toBeInTheDocument()
    expect(screen.getAllByText('Adicionado')).toHaveLength(50)
    expect(screen.getByText(/Turma 56 · Disciplina 58/)).toBeInTheDocument()
    expect(screen.queryByText(/Turma 57 · Disciplina 59/)).not.toBeInTheDocument()

    const more = screen.getByRole('button', { name: 'Mostrar mais alterações' })
    expect(more).toHaveTextContent('Mostrar mais')
    fireEvent.click(more)
    expect(useScheduleDiff).toHaveBeenLastCalledWith(42, true, 100)

    expect(screen.getAllByText('Adicionado')).toHaveLength(55)
    expect(screen.getByText(/Turma 61 · Disciplina 63/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Mostrar mais alterações' })).not.toBeInTheDocument()
  })

  it('says that the changes failed to load and lets the user try again', () => {
    const refetch = vi.fn()
    useScheduleDiff.mockImplementation(() => ({
      data: undefined, isLoading: false, isError: true, refetch,
    }))

    render(<DraftPanel draft={proposal} onApprove={vi.fn()} onReject={vi.fn()} />)
    fireEvent.click(screen.getByRole('button', { name: 'Ver alterações' }))

    expect(screen.getByRole('alert')).toHaveTextContent('Não foi possível carregar as alterações.')
    fireEvent.click(screen.getByRole('button', { name: 'Tentar novamente' }))
    expect(refetch).toHaveBeenCalledTimes(1)
  })

  it('names the class and the subject of a changed lesson', () => {
    useScheduleDiff.mockImplementation(() => ({
      data: {
        ...diff,
        physical: [{
          change_type: 'MOVED',
          lesson_id: 1,
          class_id: 7,
          subject_id: 9,
          class_name: '1.º TAS',
          subject_name: 'Inglês',
          before: { date: '2025-09-23' },
          after: { date: '2025-09-24' },
        }],
      },
      isLoading: false,
    }))

    render(<DraftPanel draft={proposal} onApprove={vi.fn()} onReject={vi.fn()} />)
    fireEvent.click(screen.getByRole('button', { name: 'Ver alterações' }))

    expect(screen.getByText('Movido').parentElement).toHaveTextContent(
      'Movido · 1.º TAS · Inglês · 23/09/2025 → 24/09/2025',
    )
  })

  it('stops asking for rows at 1000 and explains the cap', () => {
    useScheduleDiff.mockImplementation((_proposalId, _enabled, limit) => ({
      data: {
        ...diff,
        physical: [],
        groups: [],
        counts: { added: 1050, moved: 0, removed: 0, room_changed: 0, modular_updates: 0 },
        total_changes: 1050,
        requestedLimit: limit,
      },
      isLoading: false,
    }))

    render(<DraftPanel draft={proposal} onApprove={vi.fn()} onReject={vi.fn()} />)
    fireEvent.click(screen.getByRole('button', { name: 'Ver alterações' }))

    let clicks = 0
    while (screen.queryByRole('button', { name: 'Mostrar mais alterações' })) {
      fireEvent.click(screen.getByRole('button', { name: 'Mostrar mais alterações' }))
      clicks += 1
      expect(clicks).toBeLessThan(25)
    }

    expect(clicks).toBe(19)
    expect(useScheduleDiff).toHaveBeenLastCalledWith(42, true, 1000)
    expect(useScheduleDiff).not.toHaveBeenCalledWith(42, true, 1050)
    expect(screen.getByText('Só são mostradas as primeiras 1000 alterações.')).toBeInTheDocument()
  })

  it('marks a joint lesson in the proposal diff', () => {
    useScheduleDiff.mockImplementation(() => ({
      data: {
        ...diff,
        physical: [{ ...diff.physical[0], joint_class_ids: [7, 8] }],
      },
      isLoading: false,
    }))

    render(
      <DraftPanel
        draft={proposal}
        onApprove={vi.fn()}
        onReject={vi.fn()}
      />
    )

    fireEvent.click(screen.getByRole('button', { name: 'Ver alterações' }))

    expect(screen.getByText('Conjunta')).toBeInTheDocument()
  })

  it('shows the avoidable room changes next to the other metrics', () => {
    render(
      <DraftPanel
        draft={{ ...proposal, metrics: { ...proposal.metrics, avoidable_room_changes: 3 } }}
        onApprove={vi.fn()}
        onReject={vi.fn()}
      />
    )

    expect(screen.getByText(/mudanças de sala evitáveis/)).toHaveTextContent('3 mudanças de sala evitáveis')
  })

  it('uses the singular for one avoidable room change', () => {
    render(
      <DraftPanel
        draft={{ ...proposal, metrics: { ...proposal.metrics, avoidable_room_changes: 1 } }}
        onApprove={vi.fn()}
        onReject={vi.fn()}
      />
    )

    expect(screen.getByText(/mudança de sala evitável/)).toHaveTextContent('1 mudança de sala evitável')
    expect(screen.queryByText(/mudanças de sala evitáveis/)).toBeNull()
  })

  it('shows the home-room misses and the preference cost in hours', () => {
    render(
      <DraftPanel
        draft={{ ...proposal, metrics: { ...proposal.metrics, home_room_misses: 2, preference_cost_minutes: 90 } }}
        onApprove={vi.fn()}
        onReject={vi.fn()}
      />
    )

    expect(screen.getByText(/aulas fora da sala da turma/)).toHaveTextContent('2 aulas fora da sala da turma')
    expect(screen.getByText(/em blocos Adicionais/)).toHaveTextContent('1,5 h em blocos Adicionais')
  })

  it('uses the singular for one home-room miss', () => {
    render(
      <DraftPanel
        draft={{ ...proposal, metrics: { ...proposal.metrics, home_room_misses: 1 } }}
        onApprove={vi.fn()}
        onReject={vi.fn()}
      />
    )

    expect(screen.getByText(/aula fora da sala da turma/)).toHaveTextContent('1 aula fora da sala da turma')
    expect(screen.queryByText(/aulas fora da sala da turma/)).toBeNull()
  })

  it.each([
    [60, '1 h'],
    [0, '0 h'],
  ])('formats %i preference minutes as %s', (minutes, expected) => {
    render(
      <DraftPanel
        draft={{ ...proposal, metrics: { ...proposal.metrics, preference_cost_minutes: minutes } }}
        onApprove={vi.fn()}
        onReject={vi.fn()}
      />
    )

    expect(screen.getByText(/em blocos Adicionais/)).toHaveTextContent(`${expected} em blocos Adicionais`)
  })

  it('hides the home-room misses and the preference cost on an outdated proposal', () => {
    render(
      <DraftPanel
        draft={{
          ...proposal,
          is_stale: true,
          stale_reason: 'REVISIONS_CHANGED',
          can_approve: false,
          metrics: { ...proposal.metrics, home_room_misses: 2, preference_cost_minutes: 90 },
        }}
        onApprove={vi.fn()}
        onReject={vi.fn()}
      />
    )

    expect(screen.getByTestId('stale-proposal-warning')).toBeInTheDocument()
    expect(screen.queryByText(/aulas fora da sala da turma/)).toBeNull()
    expect(screen.queryByText(/em blocos Adicionais/)).toBeNull()
  })

  it('omits the home-room and preference metrics when the proposal does not report them', () => {
    render(
      <DraftPanel
        draft={proposal}
        onApprove={vi.fn()}
        onReject={vi.fn()}
      />
    )

    expect(screen.queryByText(/aulas? fora da sala da turma/)).toBeNull()
    expect(screen.queryByText(/em blocos Adicionais/)).toBeNull()
  })

  it('compares all priority measures with the published schedule and shows the fallback notice', () => {
    const metrics = {
      finish_early: '2027-03-18',
      teacher_gaps: 90,
      class_gaps: 45,
      teacher_single_lessons: 2,
      class_single_lessons: 1,
      teacher_preferences: 120,
      class_preferences: 30,
      class_same_room: 3,
      weekly_stability: 4,
      subject_pace: 2.5,
      update_stability: 5,
      subject_together: 2,
    }
    render(
      <DraftPanel
        draft={{
          ...proposal,
          metrics: {
            ...proposal.metrics,
            priorities_followed: false,
            priority_summary: {
              published: { ...metrics, finish_early: '2027-03-10', subject_together: 1 },
              proposal: metrics,
            },
          },
        }}
        onApprove={vi.fn()}
        onReject={vi.fn()}
      />
    )

    fireEvent.click(screen.getByText('Análise das prioridades'))
    const table = screen.getByRole('table', { name: 'Resumo das prioridades do horário' })
    expect(within(table).getByRole('columnheader', { name: 'Horário publicado' })).toBeInTheDocument()
    expect(screen.getByText(
      'Não foi possível seguir as prioridades definidas pela escola nesta proposta. Experimente baixar alguns critérios e gerar outra proposta.',
    )).toBeInTheDocument()
    expect(screen.getByTestId('priority-fallback-warning')).not.toHaveTextContent(/valores recomendados/i)
    expect(within(table).getAllByRole('row')).toHaveLength(13)
    expect(within(table).getByRole('rowheader', { name: 'Data da última aula' })).toBeInTheDocument()
    expect(within(table).getByRole('rowheader', { name: 'Juntar as aulas da mesma disciplina' })).toBeInTheDocument()
    expect(within(table).getByText('2027-03-18')).toBeInTheDocument()
    expect(within(table).getAllByText('1,5 h')).toHaveLength(2)
    expect(within(table).getAllByText('2,5 dias')).toHaveLength(2)
    expect(within(table).getByText('1 separação')).toBeInTheDocument()
    expect(within(table).getByText('2 separações')).toBeInTheDocument()
  })

  it('omits the published column for first generation and preserves legacy metric rendering', () => {
    render(
      <DraftPanel
        draft={{
          ...proposal,
          metrics: {
            ...proposal.metrics,
            priorities_followed: true,
            preference_cost_minutes: 90,
            priority_summary: {
              published: null,
              proposal: {
                finish_early: '2027-03-18',
                teacher_gaps: 0,
                class_gaps: 0,
                teacher_single_lessons: 0,
                class_single_lessons: 0,
                teacher_preferences: 0,
                class_preferences: 0,
                class_same_room: 0,
                weekly_stability: 0,
                subject_pace: 0,
                update_stability: 0,
                subject_together: 0,
              },
            },
          },
        }}
        onApprove={vi.fn()}
        onReject={vi.fn()}
      />
    )

    fireEvent.click(screen.getByText('Análise das prioridades'))
    const table = screen.getByRole('table', { name: 'Resumo das prioridades do horário' })
    expect(within(table).queryByRole('columnheader', { name: 'Horário publicado' })).not.toBeInTheDocument()
    expect(within(table).getAllByRole('row')).toHaveLength(13)
    expect(screen.getByText('em blocos Adicionais').parentElement).toHaveTextContent('1,5 h')
    expect(screen.queryByText(/Não foi possível seguir as prioridades/)).not.toBeInTheDocument()
  })

  it('hides the avoidable room changes on an outdated proposal', () => {
    render(
      <DraftPanel
        draft={{
          ...proposal,
          is_stale: true,
          stale_reason: 'REVISIONS_CHANGED',
          can_approve: false,
          metrics: { ...proposal.metrics, avoidable_room_changes: 3 },
        }}
        onApprove={vi.fn()}
        onReject={vi.fn()}
      />
    )

    expect(screen.getByTestId('stale-proposal-warning')).toBeInTheDocument()
    expect(screen.queryByText(/mudanças de sala evitáveis/)).toBeNull()
  })

  it('lists the published lessons that change directly before approving without opening the diff', () => {
    render(
      <DraftPanel
        draft={{
          ...proposal,
          published_changes: [
            {
              lesson_id: 5,
              class_id: 7,
              class_name: '10.º A',
              subject_id: 9,
              subject_name: 'Matemática',
              change_type: 'MOVED',
              reason_code: 'DAY_SWAP',
              reason_label: 'Troca de dia',
              before: { date: '2026-10-15', start: '09:00', end: '10:00', room_name: 'Sala 3', teacher_name: 'Ana Lima' },
              after: { date: '2026-10-16', start: '09:00', end: '10:00', room_name: 'Sala 3', teacher_name: 'Ana Lima' },
            },
            {
              lesson_id: 6,
              class_id: 7,
              class_name: '10.º A',
              subject_id: 9,
              subject_name: 'Matemática',
              change_type: 'REMOVED',
              reason_code: 'TEACHER_UNAVAILABLE',
              reason_label: 'Professor indisponível',
              before: { date: '2026-10-15', start: '11:00', end: '12:00', room_name: 'Sala 3', teacher_name: 'Ana Lima' },
              after: null,
            },
            {
              group_id: 3,
              group_name: 'Alemão',
              class_id: 7,
              class_name: '10.º A',
              change_type: 'GROUP_ON_CLOSED_DAY',
              reason_code: 'GROUP_ON_CLOSED_DAY',
              reason_label: 'Continua marcada num dia fechado',
              before: { date: '2026-10-15', start: '14:00', end: '15:00', room_name: 'Sala 4', teacher_name: 'Bruno Costa' },
              after: { date: '2026-10-15', start: '14:00', end: '15:00', room_name: 'Sala 4', teacher_name: 'Bruno Costa' },
            },
          ],
        }}
        onApprove={vi.fn()}
        onReject={vi.fn()}
      />,
    )

    // Visible immediately before approval — no click on "Ver alterações" or progressive details.
    const list = screen.getByTestId('proposal-published-changes')
    expect(list).toHaveTextContent('Aulas publicadas que mudam (3)')
    expect(list).toHaveTextContent(
      '10.º A, Matemática. Antes: 15/10/2026 09:00–10:00, Sala 3, Ana Lima. Depois: 16/10/2026 09:00–10:00, Sala 3, Ana Lima. Troca de dia.',
    )
    expect(list).toHaveTextContent(
      '10.º A, Matemática. Antes: 15/10/2026 11:00–12:00, Sala 3, Ana Lima. Depois: Retirada. Professor indisponível.',
    )
    expect(list).toHaveTextContent(
      '10.º A, Alemão. Antes: 15/10/2026 14:00–15:00, Sala 4, Bruno Costa. Depois: Mantém-se marcada. Continua marcada num dia fechado.',
    )
  })

  it('lists the hours waiting in debt directly before approving without opening the diff', () => {
    render(
      <DraftPanel
        draft={{
          ...proposal,
          deferred_published_debt: [
            {
              class_id: 7,
              class_name: '10.º A',
              subject_id: 9,
              subject_name: 'Matemática',
              minutes: 90,
              message: 'Recuperam-se depois do período publicado, com Criar aula, ou retirando semanas.',
            },
          ],
        }}
        onApprove={vi.fn()}
        onReject={vi.fn()}
      />,
    )

    expect(screen.getByTestId('proposal-deferred-debt')).toHaveTextContent(
      '10.º A, Matemática: 1 h 30 min. Recuperam-se depois do período publicado, com Criar aula, ou retirando semanas.',
    )
  })

  it('shows neither published-changes nor waiting-debt sections when both lists are empty', () => {
    render(
      <DraftPanel
        draft={{ ...proposal, published_changes: [], deferred_published_debt: [] }}
        onApprove={vi.fn()}
        onReject={vi.fn()}
      />,
    )

    expect(screen.queryByText(/Aulas publicadas que mudam/)).not.toBeInTheDocument()
    expect(screen.queryByText(/Horas em dívida à espera/)).not.toBeInTheDocument()
  })
})
