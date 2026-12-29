import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import Schedules from '../pages/Schedules'
import { renderWithRouter } from './testUtils'
import { resetClerkState } from './setup'

const mocks = vi.hoisted(() => ({
  status: null,
  publication: null,
  targetPublication: null,
  targetLoading: false,
  targetError: null,
  refetchTarget: vi.fn(),
  publicationRequest: vi.fn(),
  refetchPublication: vi.fn(),
  setPublication: vi.fn(),
  setPublicationPending: false,
  member: { teacher_id: null },
}))

function publication(overrides = {}) {
  return {
    enabled: true,
    published_until: '2026-03-08',
    proposed_until: '2026-04-05',
    min_withdraw_date: '2026-03-08',
    max_publish_date: '2026-05-03',
    can_publish: true,
    limit_reason: null,
    pending_absences_in_period: 0,
    unplaced_minutes_in_year: 0,
    ...overrides,
  }
}

vi.mock('../features/scheduling/data', () => ({
  TERMINAL_JOB_STATUSES: ['SUCCEEDED', 'FAILED', 'CANCELLED', 'STALE', 'INFEASIBLE', 'INCONCLUSIVE'],
  useSchedulerStatus: () => ({ data: mocks.status, refetch: vi.fn() }),
  useCurrentDraftSummary: () => ({ data: null, refetch: vi.fn() }),
  useApproveDraft: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useRejectDraft: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useGenerateSchedule: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useScheduleTaskStatus: () => ({ data: null }),
  useCancelScheduleTask: () => ({ mutate: vi.fn(), isPending: false }),
  useDeadlineAuthorizations: () => ({ data: { items: [] }, isError: false }),
  useGrantDeadlineAuthorizations: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useRevokeDeadlineAuthorization: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useSchedulerPublication: (enabled = true, until = null) => {
    mocks.publicationRequest(enabled, until)
    if (until) {
      return {
        data: mocks.targetPublication,
        isLoading: mocks.targetLoading,
        isError: Boolean(mocks.targetError),
        error: mocks.targetError,
        refetch: mocks.refetchTarget,
      }
    }
    return {
      data: mocks.publication,
      isLoading: false,
      isError: false,
      refetch: mocks.refetchPublication,
    }
  },
  useSetPublication: () => ({
    mutateAsync: mocks.setPublication,
    isPending: mocks.setPublicationPending,
    reset: vi.fn(),
  }),
  useWeekSchedule: () => ({ data: [], isFetching: false, isError: false, refetch: vi.fn() }),
  useLessonPlaces: () => ({ data: null, isLoading: false, isError: false, error: null, refetch: vi.fn() }),
  useMoveLesson: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useCreateLesson: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useRemoveLesson: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useUndoLessonEdit: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useLessonEdits: () => ({ data: [], isLoading: false, isError: false, error: null, refetch: vi.fn() }),
  useClassOffers: () => ({ data: [], isLoading: false, isError: false, error: null, refetch: vi.fn() }),
  useWeekOffers: () => ({ data: [], isLoading: false, isFetching: false, isError: false, error: null, refetch: vi.fn() }),
}))

vi.mock('../features/readiness/data', () => ({
  usePrevalidation: () => ({ data: { status: 'READY', issues: [] }, isFetching: false, isError: false, refetch: vi.fn() }),
  invalidatePreparationQueries: vi.fn(),
}))

vi.mock('../features/catalog/data', () => ({
  useBuildings: () => ({ data: [] }),
  useClasses: () => ({ data: [{ id: 5, name: 'Turma A' }] }),
  useClassDetails: () => ({ data: null, isLoading: false, isError: false }),
  useRooms: () => ({ data: [] }),
  useTimeslots: () => ({ data: [] }),
  useWeekGridVersions: () => ({ data: { days: [], transition_date: null } }),
}))

vi.mock('../features/schoolConfig/data', () => ({
  useCalendarEvents: () => ({ data: [] }),
}))

vi.mock('../features/members/data', () => ({
  useCurrentMember: () => ({ data: mocks.member }),
  useTeachers: () => ({ data: [] }),
}))

vi.mock('../features/roles/data', () => ({
  useTeacherRoleWeek: () => ({ data: { entries: [] }, isError: false, isLoading: false }),
}))

vi.mock('../components/WeekGrid', () => ({ default: () => <div>Week grid</div> }))
vi.mock('../components/LessonLogModal', () => ({ default: () => null }))
vi.mock('../components/schedules/KPISidebar', () => ({ default: () => null }))
vi.mock('../components/schedules/GenerationStatusPanel', () => ({ default: () => null }))
vi.mock('../components/schedules/DraftPanel', () => ({ default: () => null, DeadlineAuthorizationsList: () => null }))

function renderPage(props = {}) {
  return renderWithRouter(<Schedules initialClassId="5" initialWeekStart="2026-03-09" {...props} />)
}

describe('Schedules publication bar', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.status = {
      configured: true,
      school_year: { preferred_end_date: '2026-07-10' },
      publication_state: 'PUBLISHED',
      active_version_id: 1,
      revisions: { input: 0, planning: 0, last_completed_planning: null, last_successful_generation_at: null },
      eligibility: { can_generate: false, reasons: [], blocker: null },
      default_strategy: 'ADAPTIVE_RECOVERY',
      active_job: null,
      pending_proposal: null,
    }
    mocks.publication = publication()
    mocks.targetPublication = publication({
      published_until: '2026-04-05',
      pending_absences_in_period: 3,
      unplaced_minutes_in_year: 720,
    })
    mocks.targetLoading = false
    mocks.targetError = null
    mocks.refetchTarget = vi.fn()
    mocks.setPublication.mockResolvedValue({})
    mocks.setPublicationPending = false
    mocks.refetchPublication.mockResolvedValue({ data: publication({ published_until: '2026-03-22' }) })
    mocks.member = { teacher_id: null }
  })

  afterEach(() => {
    resetClerkState()
  })

  it('hides the bar when the option is off', () => {
    mocks.publication = publication({ enabled: false })
    renderPage()

    expect(screen.queryByText(/Publicado até/)).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^Publicar até/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Outras datas' })).not.toBeInTheDocument()
    expect(screen.queryByText('Por publicar')).not.toBeInTheDocument()
  })

  it('shows the published day, the next publish day and the other dates button', () => {
    renderPage()

    expect(screen.getByText('Publicado até 08/03/2026')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Publicar até 05/04/2026' })).toBeEnabled()
    expect(screen.getByRole('button', { name: 'Outras datas' })).toBeEnabled()
  })

  it('says that nothing is published yet when there is no published day', () => {
    mocks.publication = publication({ published_until: null })
    renderPage()

    expect(screen.getByText('Nada publicado ainda')).toBeInTheDocument()
  })

  it('disables the main button with the reason at the end of the year or twelve weeks', () => {
    mocks.publication = publication({ can_publish: false, limit_reason: 'Publicado até ao fim do ano' })
    const first = renderPage()
    expect(screen.getByRole('button', { name: 'Publicado até ao fim do ano' })).toBeDisabled()
    first.unmount()

    mocks.publication = publication({ can_publish: false, limit_reason: 'Já tem 12 semanas publicadas' })
    renderPage()
    expect(screen.getByRole('button', { name: 'Já tem 12 semanas publicadas' })).toBeDisabled()
  })

  it('confirms the next four weeks with the server counts and keeps Publicar active', async () => {
    renderPage()

    fireEvent.click(screen.getByRole('button', { name: 'Publicar até 05/04/2026' }))

    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText('Publicar até 05/04/2026')).toBeInTheDocument()
    expect(mocks.publicationRequest).toHaveBeenCalledWith(true, '2026-04-05')
    expect(within(dialog).getByText('Faltas por decidir nessas semanas: 3')).toBeInTheDocument()
    expect(within(dialog).getByText('Horas por colocar no ano: 12 h')).toBeInTheDocument()
    expect(within(dialog).getByText('Gerar de novo não altera estas semanas.')).toBeInTheDocument()
    const confirm = within(dialog).getByRole('button', { name: 'Publicar' })
    expect(confirm).toBeEnabled()

    fireEvent.click(confirm)

    await waitFor(() => expect(mocks.setPublication).toHaveBeenCalledWith({
      published_until: '2026-04-05',
      expected_published_until: '2026-03-08',
    }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  })

  it('reloads the state and shows the current day after a publication conflict', async () => {
    mocks.setPublication.mockRejectedValueOnce({
      response: {
        status: 409,
        data: {
          detail: {
            code: 'publication_conflict',
            message: 'server text',
            context: { published_until: '2026-03-22' },
          },
        },
      },
    })
    renderPage()

    fireEvent.click(screen.getByRole('button', { name: 'Publicar até 05/04/2026' }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Publicar' }))

    expect(await screen.findByText(
      'O último dia publicado mudou entretanto. Publicado até 22/03/2026.',
    )).toBeInTheDocument()
    expect(mocks.refetchPublication).toHaveBeenCalled()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('refuses with "Esta semana já começou." a day before the withdrawal floor', async () => {
    renderPage()

    fireEvent.click(screen.getByRole('button', { name: 'Outras datas' }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.change(within(dialog).getByLabelText('Último dia publicado'), {
      target: { value: '2026-03-01' },
    })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Continuar' }))

    expect(within(dialog).getByText('Esta semana já começou.')).toBeInTheDocument()
    expect(mocks.setPublication).not.toHaveBeenCalled()
    expect(within(dialog).getByLabelText('Último dia publicado')).toBeInTheDocument()
  })

  it('accepts the last day of the year even when the next withdrawal would have started', async () => {
    mocks.publication = publication({
      published_until: '2027-06-27',
      proposed_until: '2027-07-02',
      min_withdraw_date: '2027-07-04',
      max_publish_date: '2027-07-02',
    })
    mocks.targetPublication = publication({
      published_until: '2027-06-27',
      pending_absences_in_period: 0,
      unplaced_minutes_in_year: 0,
    })
    renderPage()

    fireEvent.click(screen.getByRole('button', { name: 'Outras datas' }))
    const dialog = await screen.findByRole('dialog')
    const input = within(dialog).getByLabelText('Último dia publicado')
    expect(input).not.toHaveAttribute('min')
    expect(input).toHaveAttribute('max', '2027-07-02')
    fireEvent.change(input, { target: { value: '2027-07-02' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Continuar' }))

    expect(within(dialog).queryByText('Esta semana já começou.')).not.toBeInTheDocument()
    expect(await within(dialog).findByText('Publicar até 02/07/2027')).toBeInTheDocument()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Publicar' }))

    await waitFor(() => expect(mocks.setPublication).toHaveBeenCalledWith({
      published_until: '2027-07-02',
      expected_published_until: '2027-06-27',
    }))
  })

  it('leaves out the unplaced hours in the year when withdrawing weeks', async () => {
    mocks.publication = publication({
      published_until: '2026-04-05',
      proposed_until: '2026-05-03',
    })
    mocks.targetPublication = publication({
      published_until: '2026-04-05',
      pending_absences_in_period: 2,
      unplaced_minutes_in_year: 720,
    })
    renderPage()

    fireEvent.click(screen.getByRole('button', { name: 'Outras datas' }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.change(within(dialog).getByLabelText('Último dia publicado'), {
      target: { value: '2026-03-22' },
    })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Continuar' }))

    expect(await within(dialog).findByText('Faltas por decidir nessas semanas: 2')).toBeInTheDocument()
    expect(within(dialog).queryByText(/Horas por colocar no ano/)).not.toBeInTheDocument()
  })

  it('offers to try again when the target week counts fail', async () => {
    mocks.targetError = {
      response: {
        status: 503,
        data: { detail: { code: 'service_unavailable', message: 'Tente novamente dentro de instantes.' } },
      },
    }
    renderPage()

    fireEvent.click(screen.getByRole('button', { name: 'Publicar até 05/04/2026' }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByRole('button', { name: 'Publicar' })).toBeDisabled()

    fireEvent.click(within(dialog).getByRole('button', { name: 'Tentar novamente' }))
    expect(mocks.refetchTarget).toHaveBeenCalledTimes(1)
  })

  it('withdraws weeks from Outras datas after confirming', async () => {
    mocks.publication = publication({ published_until: '2026-04-05', proposed_until: '2026-05-03' })
    mocks.targetPublication = publication({ published_until: '2026-04-05', pending_absences_in_period: 0 })
    renderPage()

    fireEvent.click(screen.getByRole('button', { name: 'Outras datas' }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.change(within(dialog).getByLabelText('Último dia publicado'), {
      target: { value: '2026-03-22' },
    })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Continuar' }))

    expect(await within(dialog).findByText('Retirar semanas até 22/03/2026')).toBeInTheDocument()
    expect(within(dialog).queryByText('Gerar de novo não altera estas semanas.')).not.toBeInTheDocument()
    expect(mocks.publicationRequest).toHaveBeenCalledWith(true, '2026-03-22')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Retirar' }))

    await waitFor(() => expect(mocks.setPublication).toHaveBeenCalledWith({
      published_until: '2026-03-22',
      expected_published_until: '2026-04-05',
    }))
  })

  it('marks the weekly grid as Por publicar when the week is after the published day', () => {
    renderPage()

    expect(screen.getByText('Por publicar')).toBeInTheDocument()
  })

  it('does not mark a week that is fully published', () => {
    mocks.publication = publication({ published_until: '2026-03-15' })
    renderPage()

    expect(screen.queryByText('Por publicar')).not.toBeInTheDocument()
  })

  it('hides the bar and the note in a read-only view', () => {
    renderPage({ readOnly: true })

    expect(screen.queryByText('Publicado até 08/03/2026')).not.toBeInTheDocument()
    expect(screen.queryByText('Por publicar')).not.toBeInTheDocument()
  })
})
