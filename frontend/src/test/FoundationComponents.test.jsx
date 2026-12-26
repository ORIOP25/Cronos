import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import GuidedFormShell from '../components/GuidedFormShell'
import { ConflictResolutionModal } from '../features/foundation/components/ConflictResolutionModal'
import { DaysStep } from '../features/foundation/components/DaysStep'
import { InternshipFlowsStep } from '../features/foundation/components/InternshipFlowsStep'
import { PeriodStep } from '../features/foundation/components/PeriodStep'
import { PreviewStep } from '../features/foundation/components/PreviewStep'
import { SchoolCalendarStep } from '../features/foundation/components/SchoolCalendarStep'
import { SummaryStep } from '../features/foundation/components/SummaryStep'
import { initialFoundationDraftValues } from '../features/foundation/foundationModel'

let fakeTimersEnabled = false

afterEach(() => {
  if (fakeTimersEnabled) {
    act(() => {
      vi.runOnlyPendingTimers()
    })
    fakeTimersEnabled = false
  }
  cleanup()
  vi.useRealTimers()
})

const values = {
  ...initialFoundationDraftValues,
  school_start_date: '2025-09-15',
  preferred_end_date: '2026-06-30',
  school_hard_end_date: '2026-07-31',
}

describe('Foundation step components', () => {
  it('keeps date validation feedback visible', () => {
    render(
      <PeriodStep
        values={initialFoundationDraftValues}
        fieldErrors={{
          school_start_date: 'Indique a data de início do ano letivo.',
          school_hard_end_date: 'Indique a data de fim do ano letivo.',
        }}
        onChange={vi.fn()}
      />,
    )

    expect(screen.getByText('Indique a data de início do ano letivo.')).toHaveClass('d-block')
    expect(screen.getByText('Indique a data de fim do ano letivo.')).toHaveClass('d-block')
  })

  it('announces the days validation error', () => {
    render(
      <DaysStep
        values={{ ...values, days_of_week: [] }}
        fieldErrors={{ days_of_week: 'Selecione pelo menos um dia de aulas na semana.' }}
        onChange={vi.fn()}
      />,
    )

    expect(screen.getByRole('alert')).toHaveTextContent('Selecione pelo menos um dia de aulas na semana.')
  })

  it('renders a compact preview with tabular time ranges and no empty pause label', () => {
    const { container } = render(
      <PreviewStep
        values={{
          ...values,
          days_of_week: [0, 2, 4],
          opening_time: '09:00',
          closing_time: '12:30',
          slot_duration_minutes: 60,
          break_duration_minutes: 0,
          break_overrides: [{ after_slot: 2, duration_minutes: 10 }],
        }}
        fieldErrors={{}}
      />,
    )

    expect(container.querySelector('.badge')).toBeNull()
    expect(screen.getByText(/Segunda, Quarta, Sexta/)).toBeInTheDocument()
    expect(screen.getByText('09:00 — 10:00')).toHaveClass('tabular-nums')
    expect(screen.getByText('Pausa de 10 min')).toBeInTheDocument()
    expect(screen.queryByText('Sem pausa')).not.toBeInTheDocument()
    expect(container.querySelector('.font-monospace')).toBeNull()
  })

  it('formats the school period dates in the calendar step', () => {
    render(<SchoolCalendarStep values={values} onChange={vi.fn()} />)

    expect(screen.getByText(/período 15\/09\/2025 a 31\/07\/2026/)).toBeInTheDocument()
    expect(screen.queryByText(/2025-09-15/)).not.toBeInTheDocument()
  })

  it('formats dates and uses plain language in the summary', () => {
    render(
      <SummaryStep
        values={{
          ...values,
          internship_flows: [{ name: 'Estágio 10.º', start_date: '2026-02-02', end_date: '2026-02-13' }],
        }}
        organizationName="Escola Foundation"
        confirmed={false}
        onConfirmedChange={vi.fn()}
      />,
    )

    expect(screen.getByText('15/09/2025')).toBeInTheDocument()
    expect(screen.getByText('30/06/2026')).toBeInTheDocument()
    expect(screen.getByText('31/07/2026')).toBeInTheDocument()
    expect(screen.getByText('Estágio 10.º (02/02/2026 a 13/02/2026)')).toBeInTheDocument()
    expect(screen.getByText(/criando a grelha horária e desbloqueando/i)).toBeInTheDocument()
    expect(screen.queryByText(/grelha horária canónica/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/2026-02-02/)).not.toBeInTheDocument()
  })

  it('renders internship flows as divided compact rows with explicit button types', () => {
    const onChange = vi.fn()
    const { container } = render(
      <InternshipFlowsStep
        values={{
          ...values,
          internship_flows: [{ name: 'Estágio 10.º', start_date: '2026-02-02', end_date: '2026-02-13' }],
        }}
        fieldErrors={{}}
        onChange={onChange}
      />,
    )

    expect(container.querySelector('.card')).toBeNull()
    expect(container.querySelector('.foundation-internship-flows')).toBeInTheDocument()
    const removeButton = screen.getByRole('button', { name: 'Remover fluxo 1' })
    const addButton = screen.getByRole('button', { name: /adicionar fluxo/i })
    expect(removeButton).toHaveAttribute('type', 'button')
    expect(addButton).toHaveAttribute('type', 'button')

    fireEvent.click(removeButton)
    expect(onChange).toHaveBeenCalledWith('internship_flows', [])
  })

  it('renders the conflict modal with a plain title and no close control', () => {
    fakeTimersEnabled = true
    vi.useFakeTimers()
    render(
      <ConflictResolutionModal
        isOpen
        onReload={vi.fn()}
        reloadError=""
      />,
    )
    act(() => {
      vi.runOnlyPendingTimers()
    })

    const title = screen.getByText('Estes dados foram alterados')
    expect(title).not.toHaveClass('text-warning')
    expect(title.textContent).not.toContain('⚠️')
    expect(document.querySelector('.modal-header .btn-close')).toBeNull()
  })
})

describe('GuidedFormShell', () => {
  it('renders the title block without the empty decorative placeholder', () => {
    const { container } = render(
      <GuidedFormShell eyebrow="Fundação Escolar" title="Configuração Base da Escola" summary="Resumo">
        <div>Conteúdo</div>
      </GuidedFormShell>,
    )

    expect(container.querySelector('.guided-form-shell__visual')).toBeNull()
    expect(screen.getByText('Fundação Escolar')).toHaveClass('guided-form-shell__eyebrow')
    expect(screen.getByRole('heading', { level: 1, name: 'Configuração Base da Escola' })).toBeInTheDocument()
  })
})
