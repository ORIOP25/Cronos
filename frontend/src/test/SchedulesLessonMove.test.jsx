import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useLocation } from 'react-router-dom'
import Schedules from '../pages/Schedules'
import { renderWithRouter } from './testUtils'

const mocks = vi.hoisted(() => ({
  status: null,
  slot: null,
  places: null,
  move: vi.fn(),
  remove: vi.fn(),
  weekGrids: vi.fn(),
  weekRequest: vi.fn(),
  weekOffers: [],
  weekOffersRequest: vi.fn(),
  weekOffersError: false,
  weekOffersRefetch: vi.fn(),
}))

vi.mock('../features/scheduling/data', () => ({
  TERMINAL_JOB_STATUSES: ['SUCCEEDED', 'FAILED', 'CANCELLED', 'STALE', 'INFEASIBLE', 'INCONCLUSIVE'],
  useSchedulerStatus: () => ({ data: mocks.status, refetch: vi.fn() }),
  useSchedulerPublication: () => ({ data: null, refetch: vi.fn() }),
  useSetPublication: () => ({ mutateAsync: vi.fn(), isPending: false, reset: vi.fn() }),
  useCurrentDraftSummary: () => ({ data: null, refetch: vi.fn() }),
  useApproveDraft: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useRejectDraft: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useGenerateSchedule: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useScheduleTaskStatus: () => ({ data: null }),
  useCancelScheduleTask: () => ({ mutate: vi.fn(), isPending: false }),
  useDeadlineAuthorizations: () => ({ data: { items: [] }, isError: false }),
  useGrantDeadlineAuthorizations: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useRevokeDeadlineAuthorization: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useWeekSchedule: (...args) => {
    mocks.weekRequest(...args)
    return { data: [], isFetching: false, isError: false, refetch: vi.fn() }
  },
  useLessonPlaces: () => ({ data: mocks.places, isLoading: false, isError: false, error: null, refetch: vi.fn() }),
  useMoveLesson: () => ({ mutateAsync: mocks.move, isPending: false }),
  useCreateLesson: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useRemoveLesson: () => ({ mutateAsync: mocks.remove, isPending: false }),
  useUndoLessonEdit: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useLessonEdits: () => ({ data: [], isLoading: false, isError: false, error: null, refetch: vi.fn() }),
  useClassOffers: () => ({ data: [], isLoading: false, isError: false, error: null, refetch: vi.fn() }),
  useWeekOffers: (...args) => {
    mocks.weekOffersRequest(...args)
    return {
      data: mocks.weekOffersError ? undefined : mocks.weekOffers,
      isLoading: false,
      isError: mocks.weekOffersError,
      error: mocks.weekOffersError ? { message: 'fail' } : null,
      refetch: mocks.weekOffersRefetch,
    }
  },
}))

vi.mock('../features/readiness/data', () => ({
  usePrevalidation: () => ({ data: { status: 'READY', issues: [] }, isFetching: false, isError: false, refetch: vi.fn() }),
  invalidatePreparationQueries: vi.fn(),
}))

vi.mock('../features/catalog/data', () => ({
  useBuildings: () => ({ data: [] }),
  useClasses: () => ({ data: [{ id: 5, name: 'Turma A' }] }),
  useClassDetails: () => ({ data: null, isLoading: false, isError: false }),
  useRooms: () => ({ data: [{ id: 9, name: 'Sala 9' }] }),
  useTimeslots: () => ({ data: [] }),
  useWeekGridVersions: mocks.weekGrids,
}))

vi.mock('../features/schoolConfig/data', () => ({
  useCalendarEvents: () => ({ data: [] }),
}))

vi.mock('../features/members/data', () => ({
  useCurrentMember: () => ({
    data: {
      teacher_id: null,
      access_status: 'active',
      lifecycle_status: 'active',
      capabilities: ['admin'],
    },
  }),
  useTeachers: () => ({ data: [] }),
}))

vi.mock('../features/roles/data', () => ({
  useTeacherRoleWeek: () => ({ data: { entries: [] }, isError: false, isLoading: false }),
}))

vi.mock('../features/operations/data', () => ({
  useUpsertLessonLog: () => ({ isPending: false, mutateAsync: vi.fn() }),
}))

vi.mock('../components/WeekGrid', () => ({
  default: ({ onOpenOperationalAction }) => (
    <button type="button" onClick={() => onOpenOperationalAction?.(mocks.slot)}>Abrir aula</button>
  ),
}))

vi.mock('../components/schedules/KPISidebar', () => ({ default: () => null }))
vi.mock('../components/schedules/GenerationStatusPanel', () => ({ default: () => null }))

const referenceDate = new Date('2026-09-14T09:00:00Z').getTime()

function LocationProbe() {
  const location = useLocation()
  return <output data-testid="location-probe">{location.pathname}{location.search}</output>
}

function searchParams() {
  const text = screen.getByTestId('location-probe').textContent
  return new URLSearchParams(text.split('?')[1] ?? '')
}

const status = {
  configured: true,
  school_year: { preferred_end_date: '2027-06-15' },
  publication_state: 'PUBLISHED',
  active_version_id: 5,
  revisions: { input: 0, planning: 0, last_completed_planning: null, last_successful_generation_at: null },
  eligibility: { can_generate: true, reasons: [], blocker: null },
  default_strategy: 'COMPLETE_GENERATION',
  active_job: null,
  pending_proposal: null,
}

const slot = {
  id: 11,
  scheduler_lesson_id: 11,
  block_source: 'planned',
  date: '2026-09-16',
  timeslot: { start_time: '10:00:00', end_time: '11:00:00', day_of_week: 2 },
  subject: { id: 1, name: 'Matemática' },
  teacher: { id: 2, name: 'Ana Silva' },
  room: { id: 3, name: 'Sala A' },
  class_info: { id: 5, name: 'Turma A' },
  class_infos: [],
  lesson_log_status: 'PENDING',
  starts_at: '2026-09-16T10:00:00+00:00',
  ends_at: '2026-09-16T11:00:00+00:00',
  occurrence_id: null,
  is_past: false,
}

const places = {
  lesson: {
    lesson_id: 11,
    starts_at: slot.starts_at,
    date: '2026-09-16',
    start_time: '10:00:00',
    end_time: '11:00:00',
    room_id: 3,
    room_name: 'Sala A',
    subject_name: 'Matemática',
    teacher_name: 'Ana Silva',
    class_ids: [5],
    class_names: ['Turma A'],
    credit_minutes: 60,
    recovers_debt: false,
  },
  lock: null,
  places: [
    {
      date: '2026-09-17',
      start_time: '10:00:00',
      end_time: '11:00:00',
      room_id: 4,
      room_name: 'Sala B',
      reasons: [],
      notices: [],
    },
  ],
}

describe('Schedules move screen', () => {
  beforeEach(() => {
    mocks.status = status
    mocks.slot = slot
    mocks.places = places
    mocks.move.mockReset()
    mocks.remove.mockReset()
    mocks.weekGrids.mockReset()
    mocks.weekGrids.mockReturnValue({ data: { days: [], transition_date: null } })
    mocks.weekRequest.mockReset()
    mocks.weekOffers = []
    mocks.weekOffersRequest.mockReset()
    mocks.weekOffersError = false
    mocks.weekOffersRefetch.mockReset()
  })

  it('goes from the modal to the move screen and back with Cancelar', async () => {
    renderWithRouter(<Schedules initialClassId="5" referenceDate={referenceDate} />)

    fireEvent.click(screen.getByRole('button', { name: 'Abrir aula' }))
    expect(screen.getByRole('dialog')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Mover aula' }))

    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(await screen.findByRole('heading', { name: 'Mover aula' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Mover para quinta 17, 10:00, Sala B' })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Cancelar' }))

    await waitFor(() => expect(screen.queryByRole('heading', { name: 'Mover aula' })).not.toBeInTheDocument())
    expect(screen.getByRole('button', { name: 'Abrir aula' })).toBeInTheDocument()
    expect(document.activeElement).toHaveAttribute('data-tutorial-target', 'schedule-grid')
  })

  it('shows the week of the new place after a move', async () => {
    const nextWeek = { ...places.places[0], date: '2026-09-23' }
    mocks.places = { ...places, places: [nextWeek] }
    mocks.move.mockResolvedValue({ edit_id: 1, lesson: { ...places.lesson, date: '2026-09-23' }, notices: [] })
    renderWithRouter(
      <Schedules initialClassId="5" initialWeekStart="2026-09-14" referenceDate={referenceDate} />,
      { withToaster: true },
    )

    fireEvent.click(screen.getByRole('button', { name: 'Abrir aula' }))
    fireEvent.click(screen.getByRole('button', { name: 'Mover aula' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Próxima semana' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Mover para quarta 23, 10:00, Sala B' }))
    fireEvent.click(screen.getByRole('button', { name: 'Mover aula' }))

    await waitFor(() => expect(screen.queryByRole('heading', { name: 'Mover aula' })).not.toBeInTheDocument())
    expect(mocks.weekGrids).toHaveBeenLastCalledWith('2026-09-21', { classId: 5, buildingId: null })
  })

  it('asks for the hours of the building of the class', () => {
    renderWithRouter(<Schedules initialClassId="5" referenceDate={referenceDate} />)

    expect(mocks.weekGrids).toHaveBeenLastCalledWith(expect.any(String), { classId: 5, buildingId: null })
    expect(screen.getByRole('button', { name: 'Criar aula' })).toBeInTheDocument()
    expect(screen.getByText('Mudanças feitas à mão')).toBeInTheDocument()
  })

  it('only asks for week offers after pressing Criar aula and lets the user leave it', () => {
    renderWithRouter(<Schedules initialClassId="5" initialWeekStart="2026-09-14" referenceDate={referenceDate} />)

    expect(mocks.weekOffersRequest).toHaveBeenLastCalledWith(5, '2026-09-14', { enabled: false })
    expect(screen.queryByRole('button', { name: 'Fechar' })).not.toBeInTheDocument()
    expect(screen.queryByText('Nenhuma hora desta semana aceita uma aula')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Criar aula' }))

    expect(mocks.weekOffersRequest).toHaveBeenLastCalledWith(5, '2026-09-14', { enabled: true })
    expect(screen.getByRole('button', { name: 'Fechar' })).toBeInTheDocument()
    expect(screen.getByText('Nenhuma hora desta semana aceita uma aula')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Fechar' }))

    expect(mocks.weekOffersRequest).toHaveBeenLastCalledWith(5, '2026-09-14', { enabled: false })
    expect(screen.getByRole('button', { name: 'Criar aula' })).toBeInTheDocument()
    expect(screen.queryByText('Nenhuma hora desta semana aceita uma aula')).not.toBeInTheDocument()
  })

  it('keeps create mode when changing week and leaves it when changing view', () => {
    renderWithRouter(<Schedules initialClassId="5" initialWeekStart="2026-09-14" referenceDate={referenceDate} />)

    fireEvent.click(screen.getByRole('button', { name: 'Criar aula' }))
    fireEvent.click(screen.getByRole('button', { name: 'Próxima semana' }))

    expect(mocks.weekOffersRequest).toHaveBeenLastCalledWith(5, '2026-09-21', { enabled: true })
    expect(screen.getByRole('button', { name: 'Fechar' })).toBeInTheDocument()
    expect(screen.getByText('Nenhuma hora desta semana aceita uma aula')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Professor' }))

    expect(screen.queryByRole('button', { name: 'Fechar' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Criar aula' })).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Turma' }))

    expect(screen.getByRole('button', { name: 'Criar aula' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Fechar' })).not.toBeInTheDocument()
  })

  it('reports when the week offers fail instead of claiming the week has no possible hours', () => {
    mocks.weekOffersError = true
    renderWithRouter(<Schedules initialClassId="5" initialWeekStart="2026-09-14" referenceDate={referenceDate} />)

    fireEvent.click(screen.getByRole('button', { name: 'Criar aula' }))

    expect(screen.getByRole('alert')).toHaveTextContent(
      'Não foi possível carregar as horas possíveis desta semana.',
    )
    expect(screen.queryByText('Nenhuma hora desta semana aceita uma aula')).not.toBeInTheDocument()
  })

  it('offers no empty hour before the hours of the class arrive', () => {
    mocks.weekGrids.mockReturnValue({ data: undefined })
    renderWithRouter(<Schedules initialClassId="5" referenceDate={referenceDate} />)

    expect(screen.queryByRole('button', { name: 'Criar aula' })).not.toBeInTheDocument()
    expect(screen.getByText('Mudanças feitas à mão')).toBeInTheDocument()
  })

  it.each([
    ['a read-only page', { readOnly: true }],
    ['the tutorial', { allowedActions: [] }],
  ])('offers no edits by hand in %s', (_name, props) => {
    renderWithRouter(<Schedules initialClassId="5" referenceDate={referenceDate} {...props} />)

    expect(screen.queryByRole('button', { name: 'Criar aula' })).not.toBeInTheDocument()
    expect(screen.queryByText('Mudanças feitas à mão')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Abrir aula' }))
    expect(screen.getByRole('dialog')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Mover aula' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Remover aula' })).not.toBeInTheDocument()
  })

  it('sends the exact body when the lesson dialog removes the lesson', async () => {
    mocks.remove.mockResolvedValue({ edit_id: 2, lesson: null, notices: [] })
    renderWithRouter(<Schedules initialClassId="5" referenceDate={referenceDate} />, { withToaster: true })

    fireEvent.click(screen.getByRole('button', { name: 'Abrir aula' }))
    fireEvent.click(screen.getByRole('button', { name: 'Remover aula' }))
    const confirm = screen.getByText(/Remover esta aula\?/).closest('.feedback-banner')
    fireEvent.click(within(confirm).getByRole('button', { name: 'Remover aula' }))

    await waitFor(() => expect(mocks.remove).toHaveBeenCalledWith({
      lesson_id: 11,
      shown_starts_at: slot.starts_at,
      shown_room_id: 3,
    }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  })

  it('moves and removes a lesson in the room view and returns to the same room and week', async () => {
    mocks.slot = {
      ...slot,
      class_info: { id: 5, name: 'Turma A' },
      class_infos: [{ id: 99, name: 'Outra Turma' }],
    }
    renderWithRouter(
      <><Schedules referenceDate={referenceDate} /><LocationProbe /></>,
      { initialEntries: ['/schedules?roomId=9&weekStart=2026-09-14'] },
    )

    expect(screen.getByLabelText('Sala')).toHaveValue('9')
    fireEvent.click(screen.getByRole('button', { name: 'Abrir aula' }))
    fireEvent.click(screen.getByRole('button', { name: 'Mover aula' }))

    expect(await screen.findByRole('heading', { name: 'Mover aula' })).toBeInTheDocument()
    expect(mocks.weekRequest).toHaveBeenCalledWith(5, null, '2026-09-14')

    fireEvent.click(screen.getByRole('button', { name: 'Cancelar' }))
    await waitFor(() => expect(screen.queryByRole('heading', { name: 'Mover aula' })).not.toBeInTheDocument())
    expect(screen.getByLabelText('Sala')).toHaveValue('9')
    await waitFor(() => {
      expect(searchParams().get('viewMode')).toBe('room')
      expect(searchParams().get('roomId')).toBe('9')
      expect(searchParams().get('weekStart')).toBe('2026-09-14')
    })

    fireEvent.click(screen.getByRole('button', { name: 'Abrir aula' }))
    fireEvent.click(screen.getByRole('button', { name: 'Remover aula' }))
    const confirm = screen.getByText(/Remover esta aula\?/).closest('.feedback-banner')
    fireEvent.click(within(confirm).getByRole('button', { name: 'Remover aula' }))

    await waitFor(() => expect(mocks.remove).toHaveBeenCalledWith({
      lesson_id: 11,
      shown_starts_at: slot.starts_at,
      shown_room_id: 3,
    }))
  })

  it('closes the lesson that changed before removing', async () => {
    mocks.remove.mockRejectedValue({
      response: {
        status: 409,
        data: { detail: { code: 'lesson_changed', message: 'Esta aula mudou entretanto.' } },
      },
    })
    renderWithRouter(<Schedules initialClassId="5" referenceDate={referenceDate} />)

    fireEvent.click(screen.getByRole('button', { name: 'Abrir aula' }))
    fireEvent.click(screen.getByRole('button', { name: 'Remover aula' }))
    const confirm = screen.getByText(/Remover esta aula\?/).closest('.feedback-banner')
    fireEvent.click(within(confirm).getByRole('button', { name: 'Remover aula' }))

    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  })
})
