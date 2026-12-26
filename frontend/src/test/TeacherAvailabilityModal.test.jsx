import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import TeacherAvailabilityModal from '../components/TeacherAvailabilityModal'
import { validatePresenceDraft } from '../components/TeacherPresenceSection'
import { renderWithProviders } from './testUtils'

const mocks = vi.hoisted(() => ({
  save: vi.fn(),
  savePresence: vi.fn(),
  timeslots: vi.fn(),
  availability: vi.fn(),
  presence: vi.fn(),
  presenceState: vi.fn(),
  availabilityData: vi.fn(),
  useGridSettings: vi.fn(),
  buildingsState: vi.fn(),
}))

vi.mock('../features/catalog/data', () => ({
  useBuildings: () => mocks.buildingsState(),
  useTimeslots: (options) => { mocks.timeslots(options); return {
    data: TIMESLOTS,
    isLoading: false,
    error: null,
  } },
}))

vi.mock('../features/schoolConfig/data', () => ({
  useGridSettings: (...args) => mocks.useGridSettings(...args),
}))

vi.mock('../features/operations/data', () => ({
  useTeacherAvailability: (options) => { mocks.availability(options); return {
    data: mocks.availabilityData(),
    isLoading: false,
    error: null,
  } },
  useSaveTeacherAvailability: () => ({ mutateAsync: mocks.save, isPending: false }),
  useTeacherPresence: (options) => { mocks.presence(options); return mocks.presenceState() },
  useSaveTeacherPresence: () => ({ mutateAsync: mocks.savePresence, isPending: false }),
}))

const TIMESLOTS = [
  { id: 11, day_of_week: 0, start_time: '09:00', end_time: '09:50' },
  { id: 12, day_of_week: 0, start_time: '10:00', end_time: '10:50' },
  { id: 13, day_of_week: 1, start_time: '09:00', end_time: '09:50' },
]
const LUNCH_ON = { lunch_window_start: '12:00:00', lunch_window_end: '14:00:00', lunch_min_duration_minutes: 60 }
const SAVED_GRID = {
  submitted: true,
  alternation_start: null,
  slots: [{ timeslot_id: 11, week: 1, score: 0 }],
  lunch: [],
  ...LUNCH_ON,
}
const DEFAULT_PRESENCE = { lunch_required: true, minimum_hours: null, max_gap_hours: null }

describe('TeacherAvailabilityModal', () => {
  beforeEach(() => {
    mocks.save.mockReset()
    mocks.savePresence.mockReset()
    mocks.useGridSettings.mockReset()
    mocks.buildingsState.mockReset().mockReturnValue({ data: [] })
    mocks.availabilityData.mockReset().mockReturnValue(SAVED_GRID)
    mocks.presenceState.mockReset().mockReturnValue({
      data: DEFAULT_PRESENCE,
      isLoading: false,
      isError: false,
      refetch: vi.fn(),
    })
  })

  it('opens the editor immediately while the buildings are loading', () => {
    mocks.buildingsState.mockReturnValue({ data: undefined, isLoading: true, isError: false, refetch: vi.fn() })
    renderWithProviders(<TeacherAvailabilityModal teacher={{ id: 7, name: 'Prof. QA' }} onClose={vi.fn()} />)

    expect(screen.getByRole('dialog')).toBeInTheDocument()
    expect(screen.getByText('Disponibilidade — Prof. QA')).toBeInTheDocument()
    expect(screen.getByText('A carregar disponibilidade')).toBeInTheDocument()
  })

  it('reads and saves the grid for the occurrence date', async () => {
    mocks.save.mockResolvedValue({ status: 'success', count: 1 })
    renderWithProviders(<TeacherAvailabilityModal teacher={{ id: 7, name: 'Prof. QA' }} onDate="2031-01-01" onClose={vi.fn()} />, { withToaster: true })
    expect(mocks.timeslots).toHaveBeenLastCalledWith({ onDate: '2031-01-01' })
    expect(mocks.availability).toHaveBeenLastCalledWith({ teacherId: 7, onDate: '2031-01-01' })
    fireEvent.pointerDown(screen.getByRole('button', { name: /Segunda, 09:00/i }))
    fireEvent.click(screen.getByRole('button', { name: /guardar disponibilidade/i }))
    await waitFor(() => expect(mocks.save).toHaveBeenCalledWith({
      teacherId: 7, onDate: '2031-01-01', payload: { alternation_start: null, slots: [{ timeslot_id: 11, week: 1, score: 2 }], lunch: [] },
    }))
  })
  it('lets the direction edit availability without sending an invite', async () => {
    mocks.save.mockResolvedValue({ status: 'success', count: 1 })
    renderWithProviders(<TeacherAvailabilityModal teacher={{ id: 7, name: 'Prof. QA' }} onClose={vi.fn()} />, { withToaster: true })

    expect(screen.getByText('Disponibilidade — Prof. QA')).toBeInTheDocument()
    expect(screen.getByText(/Não envia convite/i)).toBeInTheDocument()

    const saveButton = screen.getByRole('button', { name: /guardar disponibilidade/i })
    expect(saveButton).toBeDisabled()

    fireEvent.pointerDown(screen.getByRole('button', { name: /Segunda, 09:00/i }))
    await waitFor(() => expect(saveButton).toBeEnabled())

    fireEvent.click(saveButton)
    await waitFor(() => {
      expect(mocks.save).toHaveBeenCalledWith({
        teacherId: 7,
        payload: { alternation_start: null, slots: [{ timeslot_id: 11, week: 1, score: 2 }], lunch: [] },
      })
    })
    expect(await within(document.querySelector('[data-rht-toaster]')).findByText(/Disponibilidade guardada/i)).toBeInTheDocument()
  })

  it('keeps the presence section disabled until the saved rule loads (R24)', () => {
    mocks.presenceState.mockReturnValue({ data: undefined, isLoading: true, isError: false, refetch: vi.fn() })
    renderWithProviders(<TeacherAvailabilityModal teacher={{ id: 7, name: 'Prof. QA' }} onClose={vi.fn()} />)

    expect(mocks.presence).toHaveBeenLastCalledWith({ teacherId: 7 })
    expect(screen.getByText('Presença na escola')).toBeInTheDocument()
    expect(screen.getByText(/A carregar a regra de presença/)).toBeInTheDocument()
    expect(screen.getByLabelText('Mínimo de horas por presença')).toBeDisabled()
    expect(screen.getByRole('radio', { name: 'Sim' })).toBeDisabled()
  })

  it('disables the presence section when the read fails', () => {
    mocks.presenceState.mockReturnValue({ data: undefined, isLoading: false, isError: true, refetch: vi.fn() })
    renderWithProviders(<TeacherAvailabilityModal teacher={{ id: 7, name: 'Prof. QA' }} onClose={vi.fn()} />)

    expect(screen.getByText('Não foi possível carregar a regra de presença.')).toBeInTheDocument()
    expect(screen.getByLabelText('Mínimo de horas por presença')).toBeDisabled()
  })

  it('loads the saved rule and saves only the dirty presence part', async () => {
    mocks.presenceState.mockReturnValue({
      data: { lunch_required: true, minimum_hours: 3, max_gap_hours: 1 },
      isLoading: false,
      isError: false,
      refetch: vi.fn(),
    })
    mocks.savePresence.mockResolvedValue({ lunch_required: false, minimum_hours: 3, max_gap_hours: 1 })
    renderWithProviders(<TeacherAvailabilityModal teacher={{ id: 7, name: 'Prof. QA' }} onClose={vi.fn()} />)

    expect(screen.getByText('Presença na escola')).toBeInTheDocument()
    expect(screen.getByLabelText('Mínimo de horas por presença')).toHaveValue(3)
    expect(screen.getByLabelText('Tempo máximo sem aulas por presença')).toHaveValue(1)
    expect(screen.getByText('Vale para todas as grelhas e anos letivos.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Fechar', exact: true })).toBeEnabled()

    fireEvent.click(screen.getByRole('radio', { name: 'Não' }))
    expect(screen.getByRole('button', { name: 'Cancelar', exact: true })).toBeEnabled()
    const saveButton = screen.getByRole('button', { name: /guardar disponibilidade/i })
    await waitFor(() => expect(saveButton).toBeEnabled())
    fireEvent.click(saveButton)

    await waitFor(() => expect(mocks.savePresence).toHaveBeenCalledWith({
      teacherId: 7,
      payload: { lunch_required: false, minimum_hours: 3, max_gap_hours: 1 },
    }))
    expect(mocks.save).not.toHaveBeenCalled()
    expect(screen.getByRole('button', { name: 'Fechar', exact: true })).toBeEnabled()
  })

  it('defaults the gap to 1 when a minimum is set and clears it when the minimum is removed (R11)', async () => {
    mocks.savePresence.mockResolvedValue({ lunch_required: true, minimum_hours: 4, max_gap_hours: 1 })
    renderWithProviders(<TeacherAvailabilityModal teacher={{ id: 7, name: 'Prof. QA' }} onClose={vi.fn()} />)

    const minInput = screen.getByLabelText('Mínimo de horas por presença')
    expect(screen.queryByLabelText('Tempo máximo sem aulas por presença')).not.toBeInTheDocument()

    fireEvent.change(minInput, { target: { value: '4' } })
    expect(screen.getByLabelText('Tempo máximo sem aulas por presença')).toHaveValue(1)

    fireEvent.change(minInput, { target: { value: '' } })
    expect(screen.queryByLabelText('Tempo máximo sem aulas por presença')).not.toBeInTheDocument()

    fireEvent.change(minInput, { target: { value: '4' } })
    expect(screen.getByLabelText('Tempo máximo sem aulas por presença')).toHaveValue(1)

    fireEvent.click(screen.getByRole('button', { name: /guardar disponibilidade/i }))
    await waitFor(() => expect(mocks.savePresence).toHaveBeenCalledWith({
      teacherId: 7,
      payload: { lunch_required: true, minimum_hours: 4, max_gap_hours: 1 },
    }))
  })

  it('shows the exact minimum and gap validation messages without sending the rule (T08)', async () => {
    renderWithProviders(<TeacherAvailabilityModal teacher={{ id: 7, name: 'Prof. QA' }} onClose={vi.fn()} />)

    const minInput = screen.getByLabelText('Mínimo de horas por presença')
    fireEvent.change(minInput, { target: { value: '13' } })
    fireEvent.click(screen.getByRole('button', { name: /guardar disponibilidade/i }))

    expect(await screen.findByText('O mínimo tem de estar entre 1 e 12 horas.')).toBeInTheDocument()
    expect(document.getElementById('teacher-presence-minimum-hours-feedback')).toHaveAttribute('role', 'alert')
    expect(mocks.savePresence).not.toHaveBeenCalled()

    fireEvent.change(minInput, { target: { value: '3' } })
    fireEvent.change(screen.getByLabelText('Tempo máximo sem aulas por presença'), { target: { value: '13' } })
    fireEvent.click(screen.getByRole('button', { name: /guardar disponibilidade/i }))

    expect(await screen.findByText('O tempo máximo sem aulas tem de estar entre 0 e 12 horas.')).toBeInTheDocument()
    expect(mocks.savePresence).not.toHaveBeenCalled()
  })

  it('requires the minimum and gap together when only one is filled', () => {
    expect(validatePresenceDraft({ lunch_required: true, minimum_hours: 3, max_gap_hours: '' }))
      .toEqual({ max_gap_hours: 'Indique o mínimo de horas e o tempo máximo sem aulas, ou deixe os dois campos em branco.' })
    expect(validatePresenceDraft({ lunch_required: true, minimum_hours: '', max_gap_hours: 2 }))
      .toEqual({ max_gap_hours: 'Indique o mínimo de horas e o tempo máximo sem aulas, ou deixe os dois campos em branco.' })
    expect(validatePresenceDraft({ lunch_required: false, minimum_hours: 12, max_gap_hours: 0 })).toEqual({})
  })

  it('does not send a default presence while the rule is still loading (R24)', async () => {
    mocks.presenceState.mockReturnValue({ data: undefined, isLoading: true, isError: false, refetch: vi.fn() })
    mocks.save.mockResolvedValue({ status: 'success', count: 1 })
    renderWithProviders(<TeacherAvailabilityModal teacher={{ id: 7, name: 'Prof. QA' }} onClose={vi.fn()} />)

    fireEvent.pointerDown(screen.getByRole('button', { name: /Segunda, 09:00/i }))
    const saveButton = screen.getByRole('button', { name: /guardar disponibilidade/i })
    await waitFor(() => expect(saveButton).toBeEnabled())
    fireEvent.click(saveButton)

    await waitFor(() => expect(mocks.save).toHaveBeenCalledTimes(1))
    expect(mocks.savePresence).not.toHaveBeenCalled()
  })

  it('keeps the saved presence clean when the grid fails and names the grid (R23)', async () => {
    mocks.savePresence.mockResolvedValue({ lunch_required: false, minimum_hours: null, max_gap_hours: null })
    mocks.save.mockRejectedValueOnce({
      response: { status: 400, data: { detail: { code: 'bad_request', message: 'Pedido inválido.' } } },
    })
    renderWithProviders(<TeacherAvailabilityModal teacher={{ id: 7, name: 'Prof. QA' }} onClose={vi.fn()} />)

    fireEvent.pointerDown(screen.getByRole('button', { name: /Segunda, 09:00/i }))
    fireEvent.click(screen.getByRole('radio', { name: 'Não' }))

    const saveButton = screen.getByRole('button', { name: /guardar disponibilidade/i })
    await waitFor(() => expect(saveButton).toBeEnabled())
    fireEvent.click(saveButton)

    await waitFor(() => expect(mocks.save).toHaveBeenCalledTimes(1))
    expect(mocks.savePresence).toHaveBeenCalledTimes(1)
    expect(await screen.findByText('A presença ficou guardada. A grelha não foi guardada. Tente novamente.')).toBeInTheDocument()

    fireEvent.click(saveButton)
    await waitFor(() => expect(mocks.save).toHaveBeenCalledTimes(2))
    expect(mocks.savePresence).toHaveBeenCalledTimes(1)
  })

  it('keeps the presence pending when only the grid saves', async () => {
    mocks.savePresence.mockRejectedValueOnce({
      response: { status: 400, data: { detail: { code: 'validation_error', message: 'x' } } },
    })
    mocks.save.mockResolvedValue({ status: 'success', count: 1 })
    renderWithProviders(<TeacherAvailabilityModal teacher={{ id: 7, name: 'Prof. QA' }} onClose={vi.fn()} />)

    fireEvent.pointerDown(screen.getByRole('button', { name: /Segunda, 09:00/i }))
    fireEvent.click(screen.getByRole('radio', { name: 'Não' }))

    const saveButton = screen.getByRole('button', { name: /guardar disponibilidade/i })
    await waitFor(() => expect(saveButton).toBeEnabled())
    fireEvent.click(saveButton)

    await waitFor(() => expect(mocks.savePresence).toHaveBeenCalledTimes(1))
    expect(mocks.save).toHaveBeenCalledTimes(1)
    expect(await screen.findByText('A presença não foi guardada. A grelha ficou guardada. Tente novamente.')).toBeInTheDocument()

    fireEvent.click(saveButton)
    await waitFor(() => expect(mocks.savePresence).toHaveBeenCalledTimes(2))
    expect(mocks.save).toHaveBeenCalledTimes(1)
  })

  it('connects the minimum input to its help and feedback text', async () => {
    renderWithProviders(<TeacherAvailabilityModal teacher={{ id: 7, name: 'Prof. QA' }} onClose={vi.fn()} />)

    const minInput = screen.getByLabelText('Mínimo de horas por presença')
    expect(minInput).toHaveAttribute('aria-describedby', 'teacher-presence-minimum-hours-help')

    fireEvent.change(minInput, { target: { value: '13' } })
    fireEvent.click(screen.getByRole('button', { name: /guardar disponibilidade/i }))
    await screen.findByText('O mínimo tem de estar entre 1 e 12 horas.')

    expect(screen.getByLabelText('Mínimo de horas por presença')).toHaveAttribute(
      'aria-describedby',
      'teacher-presence-minimum-hours-help teacher-presence-minimum-hours-feedback',
    )
  })

  it('connects the gap input to its feedback text', async () => {
    renderWithProviders(<TeacherAvailabilityModal teacher={{ id: 7, name: 'Prof. QA' }} onClose={vi.fn()} />)

    fireEvent.change(screen.getByLabelText('Mínimo de horas por presença'), { target: { value: '3' } })
    fireEvent.change(screen.getByLabelText('Tempo máximo sem aulas por presença'), { target: { value: '13' } })
    fireEvent.click(screen.getByRole('button', { name: /guardar disponibilidade/i }))
    await screen.findByText('O tempo máximo sem aulas tem de estar entre 0 e 12 horas.')

    expect(screen.getByLabelText('Tempo máximo sem aulas por presença')).toHaveAttribute(
      'aria-describedby',
      'teacher-presence-maximum-gap-feedback',
    )
  })

  it('keeps the edited presence draft when the rule refetches', async () => {
    const { rerender } = renderWithProviders(
      <TeacherAvailabilityModal teacher={{ id: 7, name: 'Prof. QA' }} onClose={vi.fn()} />,
    )

    fireEvent.click(screen.getByRole('radio', { name: 'Não' }))
    expect(screen.getByRole('radio', { name: 'Não' })).toBeChecked()

    // A refetch returns a fresh object with the same saved values.
    mocks.presenceState.mockReturnValue({
      data: { lunch_required: true, minimum_hours: null, max_gap_hours: null },
      isLoading: false,
      isError: false,
      refetch: vi.fn(),
    })
    rerender(<TeacherAvailabilityModal teacher={{ id: 7, name: 'Prof. QA' }} onClose={vi.fn()} />)

    expect(screen.getByRole('radio', { name: 'Não' })).toBeChecked()
    fireEvent.click(screen.getByRole('button', { name: /guardar disponibilidade/i }))
    await waitFor(() => expect(mocks.savePresence).toHaveBeenCalledWith({
      teacherId: 7,
      payload: { lunch_required: false, minimum_hours: null, max_gap_hours: null },
    }))
  })

  it('still saves the grid when the presence read fails', async () => {
    mocks.presenceState.mockReturnValue({ data: undefined, isLoading: false, isError: true, refetch: vi.fn() })
    mocks.save.mockResolvedValue({ status: 'success', count: 1 })
    renderWithProviders(<TeacherAvailabilityModal teacher={{ id: 7, name: 'Prof. QA' }} onClose={vi.fn()} />)

    fireEvent.pointerDown(screen.getByRole('button', { name: /Segunda, 09:00/i }))
    const saveButton = screen.getByRole('button', { name: /guardar disponibilidade/i })
    await waitFor(() => expect(saveButton).toBeEnabled())
    fireEvent.click(saveButton)

    await waitFor(() => expect(mocks.save).toHaveBeenCalledTimes(1))
    expect(mocks.savePresence).not.toHaveBeenCalled()
  })
  describe('school marks', () => {
    const open = () => renderWithProviders(
      <TeacherAvailabilityModal teacher={{ id: 7, name: 'Prof. QA' }} onClose={vi.fn()} />,
    )
    const savedBody = () => mocks.save.mock.calls.at(-1)[0].payload

    it('says explicitly that a teacher with no proposal is available at any hour', () => {
      mocks.availabilityData.mockReturnValue({ submitted: false, alternation_start: null, slots: [], lunch: [] })
      open()
      expect(screen.getByText(/Sem proposta: disponível a qualquer hora/)).toBeInTheDocument()
    })

    it('does not show the no-proposal message once the grid was submitted', () => {
      open()
      expect(screen.queryByText(/Sem proposta/)).not.toBeInTheDocument()
    })

    it('offers the school marks and no old level names', () => {
      open()
      const toolbar = screen.getByRole('toolbar', { name: /ferramentas de disponibilidade/i })
      expect(within(toolbar).getAllByRole('button').map((button) => button.textContent.trim()))
        .toEqual(['Aulas', 'Adicionais', 'Cargos', 'Em branco'])
      expect(document.body.textContent).not.toMatch(/Preferencial|Neutro|Evitar|Impossível/)
    })

    it('shows the start date and week tabs only while the alternation switch is on', () => {
      open()
      const alternation = screen.getByLabelText('Alterna de 15 em 15 dias')
      expect(alternation).not.toBeChecked()
      expect(screen.queryByLabelText('Início da alternância')).not.toBeInTheDocument()
      expect(screen.queryByRole('tab', { name: 'Semana 1' })).not.toBeInTheDocument()

      fireEvent.click(alternation)
      expect(screen.getByLabelText('Início da alternância')).toBeInTheDocument()
      expect(screen.getByRole('tab', { name: 'Semana 1' })).toHaveAttribute('aria-selected', 'true')
      expect(screen.getByRole('tab', { name: 'Semana 2' })).toHaveAttribute('aria-selected', 'false')

      fireEvent.click(alternation)
      expect(screen.queryByRole('tab', { name: 'Semana 2' })).not.toBeInTheDocument()
    })

    it('saves week 2 edits without touching week 1 and sends the exact body', async () => {
      mocks.availabilityData.mockReturnValue({
        submitted: true,
        alternation_start: '2031-01-06',
        slots: [{ timeslot_id: 11, week: 1, score: 2 }, { timeslot_id: 11, week: 2, score: 0 }],
        lunch: [{ weekday: 0, week: 1, start_time: '12:30:00' }],
      })
      mocks.save.mockResolvedValue({ status: 'success', count: 3 })
      open()
      fireEvent.click(screen.getByRole('tab', { name: 'Semana 2' }))
      expect(screen.getByRole('button', { name: /Segunda, 09:00, estado guardado: Adicionais/ })).toBeInTheDocument()
      fireEvent.pointerDown(screen.getByRole('button', { name: /Segunda, 10:00/ }))
      fireEvent.click(screen.getByRole('button', { name: /guardar disponibilidade/i }))
      await waitFor(() => expect(mocks.save).toHaveBeenCalledTimes(1))
      expect(savedBody()).toEqual({
        alternation_start: '2031-01-06',
        slots: [
          { timeslot_id: 11, week: 1, score: 2 },
          { timeslot_id: 11, week: 2, score: 0 },
          { timeslot_id: 12, week: 2, score: 2 },
        ],
        lunch: [{ weekday: 0, week: 1, start_time: '12:30' }],
      })
      fireEvent.click(screen.getByRole('tab', { name: 'Semana 1' }))
      expect(screen.getByRole('button', { name: /Segunda, 10:00, estado guardado: Em branco/ })).toBeInTheDocument()
    })

    it('sends no week 2 data when the alternation is switched off', async () => {
      mocks.availabilityData.mockReturnValue({
        submitted: true,
        alternation_start: '2031-01-06',
        slots: [{ timeslot_id: 11, week: 1, score: 2 }, { timeslot_id: 11, week: 2, score: 0 }],
        lunch: [{ weekday: 0, week: 2, start_time: '12:30:00' }],
      })
      mocks.save.mockResolvedValue({ status: 'success', count: 1 })
      open()
      fireEvent.click(screen.getByLabelText('Alterna de 15 em 15 dias'))
      fireEvent.click(screen.getByRole('button', { name: /guardar disponibilidade/i }))
      await waitFor(() => expect(mocks.save).toHaveBeenCalledTimes(1))
      expect(savedBody()).toEqual({
        alternation_start: null,
        slots: [{ timeslot_id: 11, week: 1, score: 2 }],
        lunch: [],
      })
    })

    it('picks a lunch start per day and sends it', async () => {
      mocks.save.mockResolvedValue({ status: 'success', count: 1 })
      open()
      fireEvent.change(screen.getByLabelText('Almoço de Terça'), { target: { value: '12:30' } })
      fireEvent.click(screen.getByRole('button', { name: /guardar disponibilidade/i }))
      await waitFor(() => expect(mocks.save).toHaveBeenCalledTimes(1))
      expect(savedBody()).toEqual({
        alternation_start: null,
        slots: [{ timeslot_id: 11, week: 1, score: 0 }],
        lunch: [{ weekday: 1, week: 1, start_time: '12:30' }],
      })
    })

    it('explains and disables lunch when the school lunch rule is off', () => {
      mocks.availabilityData.mockReturnValue({
        ...SAVED_GRID,
        lunch_window_start: null,
        lunch_window_end: null,
        lunch_min_duration_minutes: null,
      })
      open()
      expect(screen.getByText(/regra de almoço da escola está desligada/i)).toBeInTheDocument()
      expect(screen.getByLabelText('Almoço de Segunda')).toBeDisabled()
      expect(mocks.useGridSettings).not.toHaveBeenCalled()
    })

    it('enables lunch from the teacher availability without reading admin grid settings', () => {
      open()
      const lunch = screen.getByLabelText('Almoço de Segunda')
      expect(lunch).toBeEnabled()
      expect(lunch).toHaveAttribute('min', '12:00')
      expect(lunch).toHaveAttribute('max', '14:00')
      expect(mocks.useGridSettings).not.toHaveBeenCalled()
    })

    it('clears week 2 edits when alternation is switched off', () => {
      open()
      const alternation = screen.getByLabelText('Alterna de 15 em 15 dias')
      fireEvent.click(alternation)
      expect(screen.getByText(/1 bloco alterado/i)).toBeInTheDocument()
      fireEvent.click(screen.getByRole('tab', { name: 'Semana 2' }))
      fireEvent.change(screen.getByLabelText('Almoço de Terça'), { target: { value: '12:30' } })
      fireEvent.click(alternation)

      expect(screen.queryByText(/blocos? alterados?/i)).not.toBeInTheDocument()
      expect(screen.getByRole('button', { name: /guardar disponibilidade/i })).toBeDisabled()

      fireEvent.click(alternation)
      fireEvent.click(screen.getByRole('tab', { name: 'Semana 2' }))
      expect(screen.getByLabelText('Almoço de Terça')).toHaveValue('')
    })

    it('marks an empty alternation start as invalid and links the hint', () => {
      open()
      fireEvent.click(screen.getByLabelText('Alterna de 15 em 15 dias'))
      const start = screen.getByLabelText('Início da alternância')
      expect(start).not.toHaveAttribute('aria-invalid')
      expect(screen.queryByText('Indique a data de início da alternância.')).not.toBeInTheDocument()

      fireEvent.change(start, { target: { value: '' } })
      const hint = screen.getByText('Indique a data de início da alternância.')
      expect(hint).toBeVisible()
      expect(hint).toHaveAttribute('id', 'availability-alternation-start-hint')
      expect(start).toHaveAttribute('aria-invalid', 'true')
      expect(start).toHaveAttribute('aria-describedby', 'availability-alternation-start-hint')
      expect(screen.getByRole('button', { name: /guardar disponibilidade/i })).toBeDisabled()

      fireEvent.change(start, { target: { value: '2031-01-06' } })
      expect(start).not.toHaveAttribute('aria-invalid')
      expect(start).not.toHaveAttribute('aria-describedby')
      expect(screen.queryByText('Indique a data de início da alternância.')).not.toBeInTheDocument()
      expect(screen.getByRole('button', { name: /guardar disponibilidade/i })).toBeEnabled()
    })

    it('Dia completo marks Aulas on every slot of that day in the current week only', async () => {
      mocks.availabilityData.mockReturnValue({
        submitted: true, alternation_start: '2031-01-06', slots: [{ timeslot_id: 13, week: 1, score: 3 }], lunch: [],
      })
      mocks.save.mockResolvedValue({ status: 'success', count: 3 })
      open()
      fireEvent.click(screen.getByRole('tab', { name: 'Semana 2' }))
      fireEvent.click(screen.getByRole('button', { name: 'Dia completo Segunda' }))
      fireEvent.click(screen.getByRole('button', { name: /guardar disponibilidade/i }))
      await waitFor(() => expect(mocks.save).toHaveBeenCalledTimes(1))
      expect(savedBody().slots).toEqual([
        { timeslot_id: 13, week: 1, score: 3 },
        { timeslot_id: 11, week: 2, score: 2 },
        { timeslot_id: 12, week: 2, score: 2 },
      ])
    })
  })
})
