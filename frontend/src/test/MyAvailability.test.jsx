import { act } from 'react'
import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from './testUtils'
import { resetClerkState, setClerkState } from './setup'
import MyAvailability from '../pages/MyAvailability'

const toastHost = () => document.querySelector('[data-rht-toaster]')

const TIMESLOTS = [
  { id: 1, day_of_week: 0, start_time: '08:00:00' },
  { id: 2, day_of_week: 1, start_time: '08:00:00' },
  { id: 3, day_of_week: 0, start_time: '09:00:00' },
]

const mocks = vi.hoisted(() => ({
  save: vi.fn(),
  savePending: false,
  presence: vi.fn(),
  useGridSettings: vi.fn(),
  buildings: { data: [], isLoading: false, isError: false, refetch: vi.fn() },
  member: { data: { teacher_id: 42 }, isLoading: false },
  timeslots: { data: [], isLoading: false, error: null },
  availability: { data: [], isLoading: false, error: null },
}))

vi.mock('../features/members/data', () => ({
  useCurrentMember: () => mocks.member,
}))

vi.mock('../features/catalog/data', () => ({
  useBuildings: () => mocks.buildings,
  useTimeslots: () => mocks.timeslots,
}))

vi.mock('../features/schoolConfig/data', () => ({
  useGridSettings: (...args) => mocks.useGridSettings(...args),
}))

vi.mock('../features/operations/data', () => ({
  useMyAvailability: () => mocks.availability,
  useMyPresence: () => mocks.presence(),
  useSaveAvailability: () => ({
    isPending: mocks.savePending,
    mutateAsync: mocks.save,
  }),
}))

const SAVED_GRID = {
  submitted: true,
  alternation_start: null,
  slots: [{ timeslot_id: 1, week: 1, score: 0 }],
  lunch: [],
  lunch_window_start: null,
  lunch_window_end: null,
  lunch_min_duration_minutes: null,
}
const DEFAULT_PRESENCE = { lunch_required: true, minimum_hours: null, max_gap_hours: null }

describe('MyAvailability', () => {
  beforeEach(() => {
    mocks.save.mockReset()
    mocks.savePending = false
    mocks.useGridSettings.mockReset()
    mocks.buildings = { data: [], isLoading: false, isError: false, refetch: vi.fn() }
    mocks.member = { data: { teacher_id: 42 }, isLoading: false }
    mocks.timeslots = { data: TIMESLOTS, isLoading: false, error: null }
    mocks.availability = { data: SAVED_GRID, isLoading: false, error: null }
    mocks.presence.mockReset().mockReturnValue({
      data: DEFAULT_PRESENCE,
      isLoading: false,
      isError: false,
    })
    resetClerkState()
  })

  afterEach(() => {
    resetClerkState()
  })

  it('renders the availability page with the unified title and grid name', () => {
    renderWithProviders(<MyAvailability />)

    expect(screen.getByRole('heading', { name: 'Minha disponibilidade' })).toBeVisible()
    expect(screen.getByRole('region', { name: 'Grelha de disponibilidade' })).toBeInTheDocument()
    expect(screen.queryByText(/Algo correu mal|Ocorreu um erro inesperado/i)).not.toBeInTheDocument()
  })

  it('shows the loading state with the availability title', () => {
    mocks.timeslots = { data: [], isLoading: true, error: null }
    renderWithProviders(<MyAvailability />)

    expect(screen.getByRole('heading', { name: 'Minha disponibilidade' })).toBeVisible()
    expect(screen.getByText('A carregar disponibilidade')).toBeInTheDocument()
  })

  it('shows the permission error with the availability title', () => {
    mocks.availability = { data: [], isLoading: false, error: { response: { status: 403 } } }
    renderWithProviders(<MyAvailability />)

    expect(screen.getByRole('heading', { name: 'Minha disponibilidade' })).toBeVisible()
    expect(screen.getByText('Sem permissões para consultar a disponibilidade.')).toBeInTheDocument()
  })

  it('shows the load failure with the availability title', () => {
    mocks.availability = { data: [], isLoading: false, error: { response: { status: 500 } } }
    renderWithProviders(<MyAvailability />)

    expect(screen.getByRole('heading', { name: 'Minha disponibilidade' })).toBeVisible()
    expect(screen.getByText('Não foi possível carregar a disponibilidade. Tente novamente.')).toBeInTheDocument()
  })

  it('shows the empty grid with the availability text', () => {
    mocks.timeslots = { data: [], isLoading: false, error: null }
    renderWithProviders(<MyAvailability />)

    expect(screen.getByRole('heading', { name: 'Minha disponibilidade' })).toBeVisible()
    expect(screen.getByText('A disponibilidade aparece depois de configurar a grelha horária.')).toBeInTheDocument()
  })

  it('orders the painting tools by intent and does not pre-highlight the first slot', () => {
    renderWithProviders(<MyAvailability />)

    const toolbar = screen.getByRole('toolbar', { name: /ferramentas de disponibilidade/i })
    expect(within(toolbar).getAllByRole('button').map((button) => button.textContent.trim())).toEqual([
      'Aulas',
      'Adicionais',
      'Cargos',
      'Em branco',
    ])

    const firstSlot = screen.getByRole('button', { name: /segunda, 08:00/i })
    expect(firstSlot).not.toHaveClass('is-focused')
  })

  it('hides an empty block behind an accessible label instead of a bare dash', () => {
    renderWithProviders(<MyAvailability />)

    const emptyLabel = screen.getByText('Sem bloco')
    expect(emptyLabel).toHaveClass('visually-hidden')
    expect(emptyLabel.parentElement).toHaveClass('availability-grid__empty')
    expect(within(emptyLabel.parentElement).getByText('—')).toHaveAttribute('aria-hidden', 'true')
  })

  it('confirms a saved draft with a toast and clears the pending changes', async () => {
    mocks.save.mockResolvedValue(undefined)
    renderWithProviders(<MyAvailability />, { withToaster: true })

    fireEvent.keyDown(screen.getByRole('button', { name: /segunda, 08:00/i }), { key: 'Enter' })
    expect(screen.getByText(/1 bloco alterado/i)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /guardar disponibilidade/i }))

    expect(await within(toastHost()).findByText('Disponibilidade guardada.')).toBeInTheDocument()
    expect(screen.queryByText(/blocos? alterados?/i)).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /guardar disponibilidade/i })).toBeDisabled()
  })

  it('ignores a save that resolves after the organization changed and keeps the new draft', async () => {
    let resolveSave
    mocks.save.mockImplementation(() => new Promise((resolve) => { resolveSave = resolve }))
    setClerkState({ isSignedIn: true, userId: 'user_a', orgId: 1 })
    const { rerender } = renderWithProviders(<MyAvailability />, { withToaster: true })

    fireEvent.keyDown(screen.getByRole('button', { name: /segunda, 08:00/i }), { key: 'Enter' })
    fireEvent.click(screen.getByRole('button', { name: /guardar disponibilidade/i }))
    expect(screen.getByText(/1 bloco alterado/i)).toBeInTheDocument()

    act(() => { setClerkState({ orgId: 2 }) })
    rerender(<MyAvailability />)

    await act(async () => { resolveSave() })

    expect(screen.queryByText('Disponibilidade guardada.')).not.toBeInTheDocument()
    expect(screen.getByText(/1 bloco alterado/i)).toBeInTheDocument()

    mocks.save.mockImplementation(() => Promise.resolve())
    fireEvent.click(screen.getByRole('button', { name: /guardar disponibilidade/i }))

    expect(await within(toastHost()).findByText('Disponibilidade guardada.')).toBeInTheDocument()
    expect(screen.queryByText(/blocos? alterados?/i)).not.toBeInTheDocument()
  })

  it('keeps the draft and a retry available when saving fails', async () => {
    mocks.save.mockRejectedValue({ response: { status: 500 } })
    renderWithProviders(<MyAvailability />, { withToaster: true })

    fireEvent.keyDown(screen.getByRole('button', { name: /segunda, 08:00/i }), { key: 'Enter' })
    fireEvent.click(screen.getByRole('button', { name: /guardar disponibilidade/i }))

    expect(await within(toastHost()).findByText('Não foi possível guardar a disponibilidade. Tente novamente.')).toBeInTheDocument()
    expect(screen.getByText(/1 bloco alterado/i)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /segunda, 08:00/i })).toHaveAccessibleName(/Aulas/)
    expect(screen.getByRole('button', { name: /guardar disponibilidade/i })).toBeEnabled()
  })

  it('saves the teacher grid with alternation and lunch in the exact body', async () => {
    mocks.save.mockResolvedValue({ status: 'success', count: 2 })
    renderWithProviders(<MyAvailability />)

    fireEvent.keyDown(screen.getByRole('button', { name: /segunda, 08:00/i }), { key: 'Enter' })
    fireEvent.click(screen.getByRole('button', { name: 'Cargos' }))
    fireEvent.pointerDown(screen.getByRole('button', { name: /terça, 08:00/i }))
    fireEvent.click(screen.getByRole('button', { name: /guardar disponibilidade/i }))

    await waitFor(() => expect(mocks.save).toHaveBeenCalledWith({
      teacherId: 42,
      payload: {
        alternation_start: null,
        slots: [{ timeslot_id: 1, week: 1, score: 2 }, { timeslot_id: 2, week: 1, score: 3 }],
        lunch: [],
      },
    }))
  })

  it('says a teacher with no proposal is available at any hour', () => {
    mocks.availability = { data: { submitted: false, alternation_start: null, slots: [], lunch: [] }, isLoading: false, error: null }
    renderWithProviders(<MyAvailability />)

    expect(screen.getByText(/Sem proposta: disponível a qualquer hora/)).toBeInTheDocument()
  })

  it('enables the lunch time from the availability rule without reading admin grid settings', () => {
    mocks.availability = {
      data: {
        ...SAVED_GRID,
        lunch_window_start: '12:00:00',
        lunch_window_end: '14:00:00',
        lunch_min_duration_minutes: 60,
      },
      isLoading: false,
      error: null,
    }
    renderWithProviders(<MyAvailability />)

    const lunch = screen.getByLabelText('Almoço de Segunda')
    expect(lunch).toBeEnabled()
    expect(lunch).toHaveAttribute('min', '12:00')
    expect(lunch).toHaveAttribute('max', '14:00')
    expect(mocks.useGridSettings).not.toHaveBeenCalled()
  })

  it('keeps the lunch time disabled when the availability has no school lunch rule', () => {
    renderWithProviders(<MyAvailability />)

    expect(screen.getByLabelText('Almoço de Segunda')).toBeDisabled()
    expect(screen.getByText(/regra de almoço da escola está desligada/i)).toBeInTheDocument()
    expect(mocks.useGridSettings).not.toHaveBeenCalled()
  })

  it('hides the presence card for the default rule', () => {
    renderWithProviders(<MyAvailability />)

    expect(screen.queryByRole('note')).not.toBeInTheDocument()
  })

  it('shows the direction rule as read-only text when lunch is dispensed and a minimum is set', () => {
    mocks.presence.mockReturnValue({
      data: { lunch_required: false, minimum_hours: 3, max_gap_hours: 1 },
      isLoading: false,
      isError: false,
    })
    renderWithProviders(<MyAvailability />)

    const card = screen.getByRole('note', { name: /regra de presença/i })
    expect(card).toHaveTextContent(
      'A direção definiu: hora de almoço dispensada; mínimo de 3 horas por presença; tempo máximo sem aulas de 1 hora.',
    )
    expect(within(card).queryByRole('spinbutton')).not.toBeInTheDocument()
    expect(within(card).queryByRole('textbox')).not.toBeInTheDocument()
    expect(within(card).queryByRole('button')).not.toBeInTheDocument()
  })

  it('shows lunch obrigatória when the rule keeps lunch and sets a minimum', () => {
    mocks.presence.mockReturnValue({
      data: { lunch_required: true, minimum_hours: 4, max_gap_hours: 2 },
      isLoading: false,
      isError: false,
    })
    renderWithProviders(<MyAvailability />)

    expect(screen.getByRole('note', { name: /regra de presença/i })).toHaveTextContent(
      'A direção definiu: hora de almoço obrigatória; mínimo de 4 horas por presença; tempo máximo sem aulas de 2 horas.',
    )
  })

  it('uses the singular for one hour', () => {
    mocks.presence.mockReturnValue({
      data: { lunch_required: true, minimum_hours: 1, max_gap_hours: 1 },
      isLoading: false,
      isError: false,
    })
    renderWithProviders(<MyAvailability />)

    expect(screen.getByRole('note', { name: /regra de presença/i })).toHaveTextContent(
      'A direção definiu: hora de almoço obrigatória; mínimo de 1 hora por presença; tempo máximo sem aulas de 1 hora.',
    )
  })

  it('shows an explicit error banner when the account has no associated teacher profile', () => {
    mocks.member = { data: { teacher_id: null }, isLoading: false }
    renderWithProviders(<MyAvailability />)

    expect(screen.getByRole('alert')).toHaveTextContent(/sem perfil associado/i)
    expect(screen.queryByRole('button', { name: /guardar disponibilidade/i })).not.toBeInTheDocument()
  })

  it('renders non-transient save errors in an inline FeedbackBanner instead of a toast', async () => {
    mocks.save.mockRejectedValue({ response: { status: 400 } })
    renderWithProviders(<MyAvailability />, { withToaster: true })

    fireEvent.keyDown(screen.getByRole('button', { name: /segunda, 08:00/i }), { key: 'Enter' })
    fireEvent.click(screen.getByRole('button', { name: /guardar disponibilidade/i }))

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveClass('feedback-banner--danger')
    expect(alert).toHaveTextContent('Dados de disponibilidade inválidos. Atualize a página e tente novamente.')
    expect(within(toastHost()).queryByText(/Dados de disponibilidade inválidos/)).not.toBeInTheDocument()
  })

  it('places the discard-changes action in the lower-right action bar before Guardar disponibilidade', () => {
    renderWithProviders(<MyAvailability />)

    fireEvent.keyDown(screen.getByRole('button', { name: /segunda, 08:00/i }), { key: 'Enter' })

    const toolbar = screen.getByRole('toolbar', { name: /ferramentas de disponibilidade/i })
    expect(within(toolbar).queryByRole('button', { name: 'Descartar alterações' })).not.toBeInTheDocument()

    const resetBtn = screen.getByRole('button', { name: 'Descartar alterações' })
    const saveBtn = screen.getByRole('button', { name: 'Guardar disponibilidade' })
    expect(resetBtn.parentElement).toBe(saveBtn.parentElement)
    expect(resetBtn.compareDocumentPosition(saveBtn) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('renders PageHeader above building tabs when multiple grid buildings exist', () => {
    mocks.buildings = {
      data: [
        { id: 1, name: 'Edifício A', has_own_grid: true },
        { id: 2, name: 'Edifício B', has_own_grid: true },
      ],
      isLoading: false,
      isError: false,
      refetch: vi.fn(),
    }
    renderWithProviders(<MyAvailability />)

    const heading = screen.getByRole('heading', { level: 1, name: 'Minha disponibilidade' })
    const tablist = screen.getByRole('tablist')
    expect(heading.compareDocumentPosition(tablist) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('shows a CoreUI spinner and A guardar… while saving', () => {
    mocks.savePending = true
    renderWithProviders(<MyAvailability />)

    const saveBtn = screen.getByRole('button', { name: /a guardar…/i })
    expect(saveBtn).toBeDisabled()
    expect(saveBtn.querySelector('.spinner-border')).not.toBeNull()
  })
})
