import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import LessonPlaces from '../components/schedules/LessonPlaces'
import { renderWithProviders } from './testUtils'

const mocks = vi.hoisted(() => ({
  placesResult: null,
  placesRequest: vi.fn(),
  move: vi.fn(),
  movePending: false,
  remove: vi.fn(),
  removePending: false,
  weekLessons: [],
  weekRequest: vi.fn(),
}))

vi.mock('../features/scheduling/data', () => ({
  useLessonPlaces: (lessonId, weekStart) => {
    mocks.placesRequest(lessonId, weekStart)
    return mocks.placesResult
  },
  useMoveLesson: () => ({ mutateAsync: mocks.move, isPending: mocks.movePending }),
  useRemoveLesson: () => ({ mutateAsync: mocks.remove, isPending: mocks.removePending }),
  useWeekSchedule: (...args) => {
    mocks.weekRequest(...args)
    return { data: mocks.weekLessons }
  },
}))

const lesson = {
  lesson_id: 11,
  starts_at: '2026-09-15T07:30:00+00:00',
  date: '2026-09-15',
  start_time: '08:30:00',
  end_time: '09:30:00',
  room_id: 4,
  room_name: 'Sala A',
  subject_name: 'Matemática',
  teacher_name: 'Ana Silva',
  class_ids: [5],
  class_names: ['Turma A'],
  credit_minutes: 60,
  recovers_debt: false,
}

const place = (date, startTime, endTime, roomId, roomName, reasons = [], notices = []) => ({
  date,
  start_time: startTime,
  end_time: endTime,
  room_id: roomId,
  room_name: roomName,
  reasons,
  notices,
})

const possible = place('2026-09-16', '10:30:00', '11:30:00', 7, 'Sala B')
const withNotice = place('2026-09-16', '09:30:00', '10:30:00', 8, 'Sala C', [], ['OTHER_ROOM', 'CLASS_GAP'])
const impossible = place('2026-09-15', '10:30:00', '11:30:00', null, null, ['CLASS_BUSY', 'NO_ROOM'])

const answers = (overrides = {}) => ({
  lesson,
  lock: null,
  places: [possible, withNotice, impossible],
  ...overrides,
})

function renderPlaces(props = {}) {
  const onClose = props.onClose ?? vi.fn()
  const view = renderWithProviders(
    <LessonPlaces
      lessonId={lesson.lesson_id}
      classId={5}
      initialWeekStart="2026-09-14"
      onClose={onClose}
      {...props}
    />,
    { withToaster: true },
  )
  return { ...view, onClose }
}

describe('LessonPlaces', () => {
  beforeEach(() => {
    mocks.placesResult = {
      data: answers(),
      isLoading: false,
      isError: false,
      error: null,
      refetch: vi.fn(),
    }
    mocks.placesRequest.mockReset()
    mocks.weekLessons = []
    mocks.weekRequest.mockReset()
    mocks.move.mockReset()
    mocks.movePending = false
    mocks.remove.mockReset()
    mocks.removePending = false
  })

  it('shows a possible place with its room and notices, and an impossible one with its reasons', () => {
    renderPlaces()

    expect(screen.getByRole('heading', { name: 'Mover aula' })).toBeInTheDocument()
    expect(mocks.placesRequest).toHaveBeenLastCalledWith(11, '2026-09-14')
    expect(mocks.weekRequest).toHaveBeenLastCalledWith(5, null, '2026-09-14')

    const free = screen.getByRole('button', { name: 'Mover para quarta 16, 10:30, Sala B' })
    expect(free).toHaveTextContent('Mover para aqui')
    expect(free).toHaveTextContent('Sala B')
    expect(free).toHaveAttribute('aria-pressed', 'false')

    const noted = screen.getByRole('button', {
      name: 'Mover para quarta 16, 09:30, Sala C, Muda de sala, abre um tempo livre na turma',
    })
    expect(noted).toHaveTextContent('Mover para aqui')
    expect(noted).toHaveTextContent('Sala C')
    expect(noted).toHaveTextContent('Muda de sala, abre um tempo livre na turma')

    const blocked = screen.getByText('Turma ocupada')
    expect(blocked.closest('td')).toHaveAttribute('title', 'Sem sala livre')
    expect(screen.getByText('Sem sala livre')).toHaveClass('visually-hidden')
    expect(screen.queryByRole('button', { name: /Mover para terça 15, 10:30/ })).not.toBeInTheDocument()
  })

  it('chooses a time, shows the sentence and sends the exact move body', async () => {
    mocks.move.mockResolvedValue({ edit_id: 1, lesson, notices: [] })
    const { onClose } = renderPlaces()

    expect(screen.getByText('Escolha a nova hora.')).toBeInTheDocument()
    const submit = screen.getByRole('button', { name: 'Mover aula' })
    expect(submit).toBeDisabled()

    fireEvent.click(screen.getByRole('button', { name: 'Mover para quarta 16, 10:30, Sala B' }))

    expect(screen.getByText('Matemática, terça 08:30 passa para quarta 10:30, Sala B')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Mover para quarta 16, 10:30, Sala B' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByText('Nova hora')).toBeInTheDocument()
    expect(submit).toBeEnabled()

    fireEvent.click(submit)

    await waitFor(() => expect(mocks.move).toHaveBeenCalledWith({
      lesson_id: 11,
      shown_starts_at: lesson.starts_at,
      shown_room_id: 4,
      date: '2026-09-16',
      start_time: '10:30:00',
      end_time: '11:30:00',
      room_id: 7,
    }))
    expect(await screen.findByText('Aula movida para quarta, 10:30, Sala B.')).toBeInTheDocument()
    expect(onClose).toHaveBeenCalledWith({ weekStart: '2026-09-14', date: '2026-09-16' })
  })

  it('writes the dates in the sentence when the chosen week is another one', () => {
    renderPlaces()
    fireEvent.click(screen.getByRole('button', { name: 'Mover para quarta 16, 10:30, Sala B' }))
    fireEvent.click(screen.getByRole('button', { name: 'Próxima semana' }))

    expect(screen.getByText('Escolha a nova hora.')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Mover para quarta 16, 10:30, Sala B' }))
    expect(screen.getByText('Matemática, terça 15/09 08:30 passa para quarta 16/09 10:30, Sala B')).toBeInTheDocument()
  })

  it('shows the first reason and keeps the screen when the server refuses', async () => {
    mocks.move.mockRejectedValue({
      response: { status: 409, data: { detail: { code: 'lesson_edit_refused', context: { reasons: ['CLASS_BUSY'] } } } },
    })
    const { onClose } = renderPlaces()
    fireEvent.click(screen.getByRole('button', { name: 'Mover para quarta 16, 10:30, Sala B' }))
    fireEvent.click(screen.getByRole('button', { name: 'Mover aula' }))

    expect(await screen.findByText('A aula não pode ficar aí: turma ocupada. Nada foi mudado.')).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Mover aula' })).toBeInTheDocument()
    expect(mocks.placesResult.refetch).toHaveBeenCalled()
    expect(screen.getByText('Escolha a nova hora.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Mover aula' })).toBeDisabled()
    expect(onClose).not.toHaveBeenCalled()
  })

  it('shows that the lesson changed meanwhile and refreshes the places', async () => {
    mocks.move.mockRejectedValue({
      response: { status: 409, data: { detail: { code: 'lesson_changed', context: { current: null } } } },
    })
    renderPlaces()
    fireEvent.click(screen.getByRole('button', { name: 'Mover para quarta 16, 10:30, Sala B' }))
    fireEvent.click(screen.getByRole('button', { name: 'Mover aula' }))

    expect(await screen.findByText('Esta aula mudou entretanto. O horário foi atualizado.')).toBeInTheDocument()
    expect(mocks.placesResult.refetch).toHaveBeenCalled()
    expect(screen.getByRole('heading', { name: 'Mover aula' })).toBeInTheDocument()
  })

  it('shows the lock sentence and no grid buttons', () => {
    mocks.placesResult.data = answers({ lock: 'FIXED_TIME', places: [] })
    renderPlaces()

    expect(screen.getByText('Esta aula tem hora marcada numa regra. Mude-a em Regras.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^Mover para/ })).not.toBeInTheDocument()
  })

  it('clears the choice when the week changes', () => {
    renderPlaces()
    fireEvent.click(screen.getByRole('button', { name: 'Mover para quarta 16, 10:30, Sala B' }))
    expect(screen.getByRole('button', { name: 'Mover aula' })).toBeEnabled()

    fireEvent.click(screen.getByRole('button', { name: 'Próxima semana' }))

    expect(mocks.placesRequest).toHaveBeenLastCalledWith(11, '2026-09-21')
    expect(screen.getByText('Escolha a nova hora.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Mover aula' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Mover para quarta 16, 10:30, Sala B' })).toHaveAttribute('aria-pressed', 'false')
  })

  it('clears a chosen time that disappears after a refetch', () => {
    const { rerender } = renderPlaces()
    fireEvent.click(screen.getByRole('button', { name: 'Mover para quarta 16, 10:30, Sala B' }))
    expect(screen.getByRole('button', { name: 'Mover aula' })).toBeEnabled()

    mocks.placesResult = {
      ...mocks.placesResult,
      data: answers({ places: [withNotice, impossible] }),
    }
    rerender(
      <LessonPlaces lessonId={11} classId={5} initialWeekStart="2026-09-14" onClose={vi.fn()} />,
    )
    expect(screen.getByRole('button', { name: 'Mover aula' })).toBeDisabled()
  })

  it('shows the joint lesson line', () => {
    mocks.placesResult.data = answers({
      lesson: { ...lesson, class_names: ['10.º A', '10.º B'] },
    })
    renderPlaces()

    expect(screen.getByText('Muda em todas as turmas: 10.º A, 10.º B')).toBeInTheDocument()
  })

  it('starts on the first day with a possible time and shows one column below 768 px', () => {
    const originalMatchMedia = window.matchMedia
    window.matchMedia = (query) => ({ ...originalMatchMedia(query), matches: false })
    try {
      renderPlaces()

      expect(screen.queryByRole('tablist')).not.toBeInTheDocument()
      expect(screen.getByRole('button', { name: 'Quarta 16/09' })).toHaveAttribute('aria-pressed', 'true')
      expect(screen.getByRole('button', { name: 'Terça 15/09' })).toHaveAttribute('aria-pressed', 'false')
      expect(screen.queryByRole('columnheader', { name: /Terça/ })).not.toBeInTheDocument()
      expect(screen.getByRole('columnheader', { name: /Quarta/ })).toBeInTheDocument()

      fireEvent.click(screen.getByRole('button', { name: 'Terça 15/09' }))

      expect(screen.getByRole('button', { name: 'Terça 15/09' })).toHaveAttribute('aria-pressed', 'true')
      expect(screen.getByRole('button', { name: 'Quarta 16/09' })).toHaveAttribute('aria-pressed', 'false')
      expect(screen.getByRole('columnheader', { name: /Terça/ })).toBeInTheDocument()
      expect(screen.queryByRole('columnheader', { name: /Quarta/ })).not.toBeInTheDocument()
    } finally {
      window.matchMedia = originalMatchMedia
    }
  })

  it.each([
    ['lesson_edit_unavailable', 'O horário publicado não pode ser mudado agora. Reveja a preparação do ano letivo.'],
    ['lesson_edit_no_schedule', 'Ainda não há um horário publicado para mudar.'],
    ['lesson_changed', 'Esta aula mudou entretanto. O horário foi atualizado.'],
  ])('shows the edit error message when places fail with %s', (code, message) => {
    mocks.placesResult = {
      data: undefined,
      isLoading: false,
      isError: true,
      error: {
        response: { status: 409, data: { detail: { code, message: 'Conflito.' } } },
      },
      refetch: vi.fn(),
    }
    renderPlaces()

    expect(screen.getByRole('alert')).toHaveTextContent(message)
    expect(screen.queryByText('Verifique a ligação e tente novamente.')).not.toBeInTheDocument()
  })

  it('keeps the connection text when places fail without a response', () => {
    mocks.placesResult = {
      data: undefined,
      isLoading: false,
      isError: true,
      error: { message: 'Network Error' },
      refetch: vi.fn(),
    }
    renderPlaces()

    expect(screen.getByRole('alert')).toHaveTextContent('Verifique a ligação e tente novamente.')
  })

  it('removes the lesson from the bar when no place is possible, with one confirmation and the notices', async () => {
    mocks.placesResult.data = answers({ places: [impossible] })
    mocks.remove.mockResolvedValueOnce({
      edit_id: 5,
      lesson: null,
      notices: ['CLASS_GAP', 'SHORT_DAY'],
    })
    const { onClose } = renderPlaces()

    expect(
      screen.getByText('Nenhuma hora livre nesta semana. Veja outra semana ou remova a aula.'),
    ).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Mover aula' })).not.toBeInTheDocument()

    const trigger = screen.getByRole('button', { name: 'Remover aula' })
    fireEvent.click(trigger)

    expect(screen.getAllByRole('button', { name: 'Remover aula' })).toHaveLength(1)
    const banner = screen.getByText(/Remover esta aula\?/).closest('.feedback-banner')
    expect(banner).toHaveTextContent(
      'Remover esta aula? As horas voltam a ficar por colocar e a próxima geração dá-lhes lugar.',
    )

    fireEvent.click(within(banner).getByRole('button', { name: 'Cancelar' }))
    expect(screen.queryByText(/Remover esta aula\?/)).not.toBeInTheDocument()
    expect(mocks.remove).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: 'Remover aula' }))
    const confirm = screen.getByText(/Remover esta aula\?/).closest('.feedback-banner')
    fireEvent.click(within(confirm).getByRole('button', { name: 'Remover aula' }))

    await waitFor(() => expect(mocks.remove).toHaveBeenCalledWith({
      lesson_id: 11,
      shown_starts_at: lesson.starts_at,
      shown_room_id: lesson.room_id,
    }))
    const host = document.querySelector('[data-rht-toaster]')
    expect(await within(host).findByText(
      'Aula removida. As horas ficaram por colocar. Abre um tempo livre na turma, deixa um dia curto.',
    )).toBeInTheDocument()
    expect(onClose).toHaveBeenCalledWith({ weekStart: '2026-09-14', date: '2026-09-15' })
  })

  it('names the joint classes in the removal confirmation', () => {
    mocks.placesResult.data = answers({
      lesson: { ...lesson, class_names: ['10.º A', '10.º B'] },
      places: [impossible],
    })
    renderPlaces()

    fireEvent.click(screen.getByRole('button', { name: 'Remover aula' }))

    expect(screen.getByText(/Remover esta aula\?/).closest('.feedback-banner'))
      .toHaveTextContent('Sai do horário de todas as turmas: 10.º A, 10.º B.')
  })

  it('moves focus to the removal confirmation and back to its button on Cancelar', () => {
    mocks.placesResult.data = answers({ places: [impossible] })
    renderPlaces()

    const trigger = screen.getByRole('button', { name: 'Remover aula' })
    trigger.focus()
    expect(trigger).toHaveFocus()
    fireEvent.click(trigger)

    expect(screen.getAllByRole('button', { name: 'Remover aula' })).toHaveLength(1)
    expect(document.activeElement).toHaveAttribute('tabindex', '-1')
    expect(document.activeElement).toHaveTextContent('Remover esta aula?')

    const banner = screen.getByText(/Remover esta aula\?/).closest('.feedback-banner')
    fireEvent.click(within(banner).getByRole('button', { name: 'Cancelar' }))
    expect(screen.getByRole('button', { name: 'Remover aula' })).toHaveFocus()
  })

  it('shows why the removal was refused and keeps the screen', async () => {
    mocks.placesResult.data = answers({ places: [impossible] })
    mocks.remove.mockRejectedValueOnce({
      response: {
        status: 409,
        data: {
          detail: {
            code: 'lesson_edit_refused',
            message: 'The edit breaks: CLASS_BUSY',
            context: { reasons: ['CLASS_BUSY'] },
          },
        },
      },
    })
    const { onClose } = renderPlaces()

    fireEvent.click(screen.getByRole('button', { name: 'Remover aula' }))
    const banner = screen.getByText(/Remover esta aula\?/).closest('.feedback-banner')
    fireEvent.click(within(banner).getByRole('button', { name: 'Remover aula' }))

    expect(
      await screen.findByText('A aula não pode ser removida: turma ocupada. Nada foi mudado.'),
    ).toBeInTheDocument()
    expect(onClose).not.toHaveBeenCalled()
  })

  it('shows lesson_changed on removal as a toast and closes the screen', async () => {
    mocks.placesResult.data = answers({ places: [impossible] })
    mocks.remove.mockRejectedValueOnce({
      response: {
        status: 409,
        data: {
          detail: { code: 'lesson_changed', message: 'Mudou.', context: { current: null } },
        },
      },
    })
    const { onClose } = renderPlaces()

    fireEvent.click(screen.getByRole('button', { name: 'Remover aula' }))
    const banner = screen.getByText(/Remover esta aula\?/).closest('.feedback-banner')
    fireEvent.click(within(banner).getByRole('button', { name: 'Remover aula' }))

    const host = document.querySelector('[data-rht-toaster]')
    expect(await within(host).findByText(
      'Esta aula mudou entretanto. O horário foi atualizado.',
    )).toBeInTheDocument()
    expect(onClose).toHaveBeenCalledWith({ weekStart: '2026-09-14', date: '2026-09-15' })
  })

  it('does not send a second move while the first waits, and disables the buttons meanwhile', async () => {
    let resolveMove
    mocks.move.mockImplementationOnce(() => new Promise((resolve) => { resolveMove = resolve }))
    renderPlaces()

    fireEvent.click(screen.getByRole('button', { name: 'Mover para quarta 16, 10:30, Sala B' }))
    const submit = screen.getByRole('button', { name: 'Mover aula' })
    const cancel = screen.getByRole('button', { name: 'Cancelar' })
    fireEvent.click(submit)

    expect(submit).toBeDisabled()
    expect(cancel).toBeDisabled()
    fireEvent.click(submit)
    expect(mocks.move).toHaveBeenCalledTimes(1)

    resolveMove({ edit_id: 1, lesson, notices: [] })
    expect(await screen.findByText('Aula movida para quarta, 10:30, Sala B.')).toBeInTheDocument()
  })

  it('shows the current lesson and the other lessons of the class as cards without buttons', () => {
    mocks.weekLessons = [
      {
        date: '2026-09-16',
        timeslot: { start_time: '08:30', end_time: '09:30', day_of_week: 2 },
        subject: { id: 2, name: 'História' },
        teacher: { id: 3, name: 'Rui Costa' },
        room: { id: 9, name: 'Sala D' },
        is_past: false,
        can_create_occurrence: true,
        can_decide_occurrence: false,
      },
    ]
    renderPlaces()

    const current = screen.getByText('Matemática').closest('.lesson-places__current')
    expect(current).toBeInTheDocument()
    expect(current).toHaveTextContent('Ana Silva, Sala A')

    const other = screen.getByText('História').closest('.week-grid__card')
    expect(other).toHaveClass('is-muted')
    expect(other).toHaveTextContent('Rui Costa, Sala D')
    expect(within(other).queryByRole('button')).not.toBeInTheDocument()
  })
})
