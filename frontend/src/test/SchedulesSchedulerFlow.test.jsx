import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { toast } from 'react-hot-toast'
import { MemoryRouter, useLocation } from 'react-router-dom'
import Schedules from '../pages/Schedules'
import { renderWithRouter } from './testUtils'
import { readExpiringValue, writeExpiringValue } from '../utils/expiringStorage'
import { addDays, getCurrentWeekMonday } from '../utils/formatUtils'
import { resetClerkState, setClerkState } from './setup'

const mocks = vi.hoisted(() => ({
  status: null,
  currentDraft: null,
  jobData: null,
  classes: [],
  rooms: [],
  buildings: [],
  weekGridRequest: vi.fn(),
  deadlineAuthorizations: [],
  deadlineAuthorizationsError: false,
  grantDeadlineAuthorizations: vi.fn(),
  revokeDeadlineAuthorization: vi.fn(),
  generate: vi.fn(),
  approve: vi.fn(),
  reject: vi.fn(),
  cancel: vi.fn(),
  prevalidationOptions: vi.fn(),
  taskStatus: vi.fn(),
  schedulerStatusRefetch: vi.fn(),
  currentDraftRefetch: vi.fn(),
  weekRefetch: vi.fn(),
  weekRequest: vi.fn(),
  weekLessons: [],
  gridProps: vi.fn(),
  member: { teacher_id: null },
  teachers: [],
  roleEntries: [],
  rolesError: false,
  rolesLoading: false,
  roleWeekRequest: vi.fn(),
  prevalidation: { data: null, isFetching: false, isError: false, refetch: vi.fn() },
  weekOffers: [],
  weekOffersRequest: vi.fn(),
  weekOffersError: false,
  weekOffersFetching: false,
  weekOffersRefetch: vi.fn(),
  classOffers: [],
  create: vi.fn(),
}))

vi.mock('../features/readiness/data', () => ({
  usePrevalidation: (options) => { mocks.prevalidationOptions(options); return mocks.prevalidation },
  invalidatePreparationQueries: vi.fn(),
}))

vi.mock('../hooks/useRole', () => ({
  useRole: () => ({ isAdmin: true, isTeacher: false }),
}))

vi.mock('../features/scheduling/data', () => ({
  TERMINAL_JOB_STATUSES: ['SUCCEEDED', 'FAILED', 'CANCELLED', 'STALE', 'INFEASIBLE', 'INCONCLUSIVE'],
  useSchedulerStatus: () => ({ data: mocks.status, refetch: mocks.schedulerStatusRefetch }),
  useSchedulerPublication: () => ({ data: null, refetch: vi.fn() }),
  useSetPublication: () => ({ mutateAsync: vi.fn(), isPending: false, reset: vi.fn() }),
  useCurrentDraftSummary: () => ({ data: mocks.currentDraft, refetch: mocks.currentDraftRefetch }),
  useApproveDraft: () => ({ mutateAsync: mocks.approve, isPending: false }),
  useRejectDraft: () => ({ mutateAsync: mocks.reject, isPending: false }),
  useGenerateSchedule: () => ({ mutateAsync: mocks.generate, isPending: false }),
  useScheduleTaskStatus: (jobId) => { mocks.taskStatus(jobId); return { data: mocks.jobData } },
  useCancelScheduleTask: () => ({ mutate: mocks.cancel, isPending: false }),
  useDeadlineAuthorizations: () => ({
    data: { items: mocks.deadlineAuthorizations },
    isError: mocks.deadlineAuthorizationsError,
  }),
  useGrantDeadlineAuthorizations: () => ({ mutateAsync: mocks.grantDeadlineAuthorizations, isPending: false }),
  useRevokeDeadlineAuthorization: () => ({ mutateAsync: mocks.revokeDeadlineAuthorization, isPending: false }),
  useWeekSchedule: (...args) => {
    mocks.weekRequest(...args)
    return { data: mocks.weekLessons, isFetching: false, isError: false, refetch: mocks.weekRefetch }
  },
  useLessonPlaces: () => ({ data: null, isLoading: false, isError: false, error: null, refetch: vi.fn() }),
  useMoveLesson: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useCreateLesson: () => ({ mutateAsync: mocks.create, isPending: false }),
  useRemoveLesson: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useUndoLessonEdit: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useLessonEdits: () => ({ data: [], isLoading: false, isError: false, error: null, refetch: vi.fn() }),
  useClassOffers: () => ({
    data: mocks.classOffers,
    isLoading: false,
    isError: false,
    error: null,
    refetch: vi.fn(),
  }),
  useWeekOffers: (...args) => {
    mocks.weekOffersRequest(...args)
    return {
      data: mocks.weekOffersError ? undefined : mocks.weekOffers,
      isLoading: false,
      isFetching: mocks.weekOffersFetching,
      isError: mocks.weekOffersError,
      error: mocks.weekOffersError ? { message: 'fail' } : null,
      refetch: mocks.weekOffersRefetch,
    }
  },
}))

vi.mock('../features/members/data', () => ({
  useCurrentMember: () => ({ data: mocks.member }),
  useTeachers: () => ({ data: mocks.teachers }),
}))

vi.mock('../features/roles/data', () => ({
  useTeacherRoleWeek: (teacherId, weekStart, options) => {
    mocks.roleWeekRequest(teacherId, weekStart, options)
    return {
      data: mocks.rolesError
        ? undefined
        : { teacher_id: teacherId, week_start: weekStart, week: 1, entries: mocks.roleEntries },
      isError: mocks.rolesError,
      isLoading: mocks.rolesLoading,
    }
  },
}))

vi.mock('../features/catalog/data', () => ({
  useBuildings: () => ({ data: mocks.buildings }),
  useClasses: () => ({ data: mocks.classes }),
  useClassDetails: () => ({ data: null }),
  useRooms: () => ({ data: mocks.rooms }),
  useTimeslots: () => ({ data: [] }),
  useWeekGridVersions: (...args) => {
    mocks.weekGridRequest(...args)
    return { data: { days: [], transition_date: null } }
  },
}))

vi.mock('../components/schedules/DraftPanel', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    default: ({ draft, onApprove, onReject, onAuthorizeClasses, onRevokeAuthorization, allowAuthorize }) => (
      <div>
        Rever proposta {draft.proposal_id}
        <button type="button" onClick={() => onApprove(draft.proposal_id)}>Aprovar teste</button>
        <button type="button" onClick={() => onReject(draft.proposal_id)}>Rejeitar teste</button>
        {allowAuthorize && (
          <>
            <button type="button" onClick={() => onAuthorizeClasses?.([10])}>Autorizar teste</button>
            <button type="button" onClick={() => onRevokeAuthorization?.(10)}>Revogar teste</button>
          </>
        )}
      </div>
    ),
  }
})
vi.mock('../components/WeekGrid', () => ({
  default: (props) => { mocks.gridProps(props); return <div>Week grid</div> },
}))
vi.mock('../components/LessonLogModal', () => ({
  default: ({ isAdmin, lessonLogsEnabled }) => (
    <div>Lesson log modal {isAdmin ? 'admin' : 'other'} {lessonLogsEnabled ? 'logs on' : 'logs off'}</div>
  ),
}))
vi.mock('../components/schedules/KPISidebar', () => ({ default: () => null }))
vi.mock('../components/schedules/GenerationStatusPanel', () => ({ default: () => null }))

function renderPage() {
  return renderWithRouter(<Schedules />)
}

function LocationProbe() {
  const location = useLocation()
  return <output data-testid="location-probe">{location.pathname}{location.search}</output>
}

function searchParams() {
  const text = screen.getByTestId('location-probe').textContent
  return new URLSearchParams(text.split('?')[1] ?? '')
}

const PROPOSAL_BANNER = 'Está a ver a proposta pendente. Nada muda no horário publicado até a aprovar.'

function renderClassGrid() {
  return renderWithRouter(<Schedules initialClassId="5" />)
}

function proposalStatus(overrides = {}) {
  return {
    configured: true,
    school_year: { preferred_end_date: '2027-06-15' },
    publication_state: 'UNPUBLISHED',
    active_version_id: null,
    revisions: { input: 0, planning: 0, last_completed_planning: null, last_successful_generation_at: null },
    eligibility: { can_generate: true, reasons: ['FIRST_GENERATION'], blocker: null },
    default_strategy: 'COMPLETE_GENERATION',
    active_job: null,
    pending_proposal: { proposal_id: 77, can_approve: true, is_stale: false, metrics: {} },
    ...overrides,
  }
}

describe('Schedules scheduler flow', () => {
  afterEach(() => {
    resetClerkState()
    vi.restoreAllMocks()
  })
  beforeEach(() => {
    localStorage.clear()
    sessionStorage.clear()
    mocks.generate.mockReset()
    mocks.approve.mockReset()
    mocks.reject.mockReset()
    mocks.cancel.mockReset()
    mocks.prevalidationOptions.mockReset()
    mocks.taskStatus.mockReset()
    mocks.schedulerStatusRefetch.mockReset()
    mocks.currentDraftRefetch.mockReset()
    mocks.weekRefetch.mockReset()
    mocks.weekRequest.mockReset()
    mocks.weekLessons = []
    mocks.gridProps.mockReset()
    mocks.member = { teacher_id: null }
    mocks.teachers = []
    mocks.roleEntries = []
    mocks.rolesError = false
    mocks.rolesLoading = false
    mocks.roleWeekRequest.mockReset()
    mocks.currentDraft = null
    mocks.jobData = null
    mocks.classes = []
    mocks.rooms = []
    mocks.buildings = []
    mocks.deadlineAuthorizations = []
    mocks.deadlineAuthorizationsError = false
    mocks.grantDeadlineAuthorizations.mockReset()
    mocks.revokeDeadlineAuthorization.mockReset()
    mocks.prevalidation = {
      data: { status: 'READY', fingerprint: null, issues: [] },
      isFetching: false,
      isError: false,
      refetch: vi.fn(),
    }
    mocks.weekOffers = []
    mocks.weekOffersRequest.mockReset()
    mocks.weekOffersError = false
    mocks.weekOffersFetching = false
    mocks.weekOffersRefetch.mockReset()
    mocks.classOffers = []
    mocks.create.mockReset()
  })

  it('checks teacher presence before updating a published timetable', () => {
    mocks.status = proposalStatus({ publication_state: 'PUBLISHED', active_version_id: 5, default_strategy: 'ADAPTIVE_RECOVERY', pending_proposal: null })
    mocks.prevalidation.data = { status: 'BLOCKED', issues: [{ code: 'TEACHER_PRESENCE_IMPOSSIBLE', message: 'Íris precisa de 12 horas.', route: '/members' }] }
    renderPage()
    expect(mocks.prevalidationOptions).toHaveBeenLastCalledWith({ enabled: true, strategy: 'ADAPTIVE_REPAIR' })
    expect(screen.getByRole('button', { name: 'Atualizar horário' })).toBeDisabled()
    expect(screen.getByRole('link', { name: /Íris precisa/i })).toHaveAttribute('href', '/members')
  })

  it('keeps a persisted cancellation request visible while the worker stops', () => {
    mocks.status = proposalStatus({ active_job: { id: 9 }, pending_proposal: null })
    mocks.jobData = { id: 9, status: 'RUNNING', cancellation_requested: true }
    renderPage()
    expect(screen.getByRole('button', { name: /A cancelar…/ })).toBeDisabled()
  })

  it('previews the pending proposal in the week grid when the proposal toggle is pressed', () => {
    mocks.status = proposalStatus({ publication_state: 'PUBLISHED', active_version_id: 5, default_strategy: 'ADAPTIVE_RECOVERY' })

    renderClassGrid()

    expect(screen.getByRole('button', { name: 'Horário publicado' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: 'Horário publicado' })).toHaveClass('btn-primary')
    expect(screen.getByRole('button', { name: 'Proposta pendente' })).toHaveClass('btn-outline-secondary')
    expect(screen.queryByText(PROPOSAL_BANNER)).not.toBeInTheDocument()
    expect(mocks.weekRequest).toHaveBeenLastCalledWith(5, null, expect.any(String), null)

    fireEvent.click(screen.getByRole('button', { name: 'Proposta pendente' }))

    expect(screen.getByRole('button', { name: 'Proposta pendente' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: 'Proposta pendente' })).toHaveClass('btn-primary')
    expect(screen.getByRole('button', { name: 'Horário publicado' })).toHaveClass('btn-outline-secondary')
    expect(mocks.weekRequest).toHaveBeenLastCalledWith(5, null, expect.any(String), 77)
    expect(screen.getByText(PROPOSAL_BANNER)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Horário publicado' }))

    expect(mocks.weekRequest).toHaveBeenLastCalledWith(5, null, expect.any(String), null)
    expect(screen.queryByText(PROPOSAL_BANNER)).not.toBeInTheDocument()
  })

  it.each([
    [{ teacher_id: null }, 'logs on'],
    [{ teacher_id: null, lesson_logs_enabled: false }, 'logs off'],
  ])('opens the administrator lesson log with the school switches of %j', (member, expected) => {
    mocks.status = proposalStatus({ pending_proposal: null })
    mocks.member = member

    renderClassGrid()
    act(() => { mocks.gridProps.mock.lastCall[0].onOpenOperationalAction({ id: 1 }) })

    expect(screen.getByText(`Lesson log modal admin ${expected}`)).toBeInTheDocument()
  })

  it('does not offer the proposal toggle without a pending proposal', () => {
    mocks.status = proposalStatus({ pending_proposal: null })

    renderClassGrid()

    expect(screen.queryByRole('button', { name: 'Horário publicado' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Proposta pendente' })).not.toBeInTheDocument()
  })

  it('does not offer the proposal toggle in the tutorial, which has no proposal lessons', () => {
    mocks.status = proposalStatus({ publication_state: 'PUBLISHED', active_version_id: 5, default_strategy: 'ADAPTIVE_RECOVERY' })

    renderWithRouter(<Schedules initialClassId="5" allowedActions={['GENERATE_SCHEDULE']} />)

    expect(screen.queryByRole('button', { name: 'Proposta pendente' })).not.toBeInTheDocument()
  })

  it.each([
    ['is_stale', { is_stale: true }],
    ['status STALE', { status: 'STALE' }],
  ])('does not offer the proposal toggle when the pending proposal is stale (%s)', (_label, staleFlag) => {
    mocks.status = proposalStatus({ pending_proposal: { proposal_id: 77, can_approve: false, metrics: {}, ...staleFlag } })

    renderClassGrid()

    expect(screen.queryByRole('button', { name: 'Horário publicado' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Proposta pendente' })).not.toBeInTheDocument()
  })

  it('keeps the grid read-only while the proposal is previewed', () => {
    mocks.status = proposalStatus({ publication_state: 'PUBLISHED', active_version_id: 5, default_strategy: 'ADAPTIVE_RECOVERY' })

    renderClassGrid()
    expect(mocks.gridProps.mock.lastCall[0]).toMatchObject({ isOperationalEnabled: true, perspective: 'class' })
    expect(mocks.gridProps.mock.lastCall[0].onCreateLesson).toBeTypeOf('function')
    expect(mocks.gridProps.mock.lastCall[0].onOpenOperationalAction).toEqual(expect.any(Function))

    fireEvent.click(screen.getByRole('button', { name: 'Proposta pendente' }))

    expect(mocks.gridProps.mock.lastCall[0]).toMatchObject({ isOperationalEnabled: false })
    expect(mocks.gridProps.mock.lastCall[0].onCreateLesson).toBeUndefined()
    expect(mocks.gridProps.mock.lastCall[0].onOpenOperationalAction).toBeUndefined()
  })

  it('returns to the published grid when the previewed proposal is no longer pending', () => {
    mocks.status = proposalStatus({ publication_state: 'PUBLISHED', active_version_id: 5, default_strategy: 'ADAPTIVE_RECOVERY' })
    const page = renderClassGrid()
    fireEvent.click(screen.getByRole('button', { name: 'Proposta pendente' }))
    expect(screen.getByText(PROPOSAL_BANNER)).toBeInTheDocument()

    mocks.status = proposalStatus({ publication_state: 'PUBLISHED', active_version_id: 6, pending_proposal: null })
    page.rerender(<MemoryRouter><Schedules initialClassId="5" /></MemoryRouter>)

    expect(screen.queryByRole('button', { name: 'Proposta pendente' })).not.toBeInTheDocument()
    expect(screen.queryByText(PROPOSAL_BANNER)).not.toBeInTheDocument()
    expect(mocks.weekRequest).toHaveBeenLastCalledWith(5, null, expect.any(String), null)
  })

  it('keeps the published grid when a newer proposal replaces the previewed one', () => {
    mocks.status = proposalStatus({ publication_state: 'PUBLISHED', active_version_id: 5, default_strategy: 'ADAPTIVE_RECOVERY' })
    const page = renderClassGrid()
    fireEvent.click(screen.getByRole('button', { name: 'Proposta pendente' }))

    mocks.status = proposalStatus({ publication_state: 'PUBLISHED', active_version_id: 5, default_strategy: 'ADAPTIVE_RECOVERY', pending_proposal: { proposal_id: 78, can_approve: true, is_stale: false, metrics: {} } })
    page.rerender(<MemoryRouter><Schedules initialClassId="5" /></MemoryRouter>)

    expect(screen.getByRole('button', { name: 'Horário publicado' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.queryByText(PROPOSAL_BANNER)).not.toBeInTheDocument()
    expect(mocks.weekRequest).toHaveBeenLastCalledWith(5, null, expect.any(String), null)
  })

  it('keeps tracking a newly started job after asking to cancel it', async () => {
    mocks.status = proposalStatus({ pending_proposal: null })
    mocks.generate.mockResolvedValue({ job: { id: 91 } })
    const page = renderPage()
    fireEvent.click(screen.getByRole('button', { name: 'Gerar horário' }))
    fireEvent.click(await screen.findByRole('button', { name: /iniciar gera/i }))
    await waitFor(() => expect(mocks.taskStatus).toHaveBeenLastCalledWith(91))
    mocks.jobData = { id: 91, status: 'RUNNING', cancellation_requested: false }
    page.rerender(<MemoryRouter><Schedules /></MemoryRouter>)
    fireEvent.click(screen.getByRole('button', { name: 'Cancelar geração' }))
    expect(mocks.cancel).toHaveBeenCalledWith(91, expect.any(Object))
    expect(mocks.taskStatus).toHaveBeenLastCalledWith(91)
  })

  it('shows the teacher admission error and refreshes prevalidation', async () => {
    mocks.status = proposalStatus({ pending_proposal: null })
    mocks.generate.mockRejectedValue({ response: { status: 422, data: { detail: {
      code: 'TEACHER_PRESENCE_IMPOSSIBLE', context: { teacher_issues: [{ teacher_id: 7, teacher_name: 'Íris', minimum_presence_hours: 12 }] },
    } } } })
    renderPage()
    fireEvent.click(screen.getByRole('button', { name: 'Gerar horário' }))
    fireEvent.click(await screen.findByRole('button', { name: /iniciar gera/i }))
    expect(await screen.findByText(/Íris: mínimo de 12 horas/)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Abrir Equipa' })).toHaveAttribute('href', '/members')
    expect(mocks.prevalidation.refetch).toHaveBeenCalled()
  })

  it.each(['approve', 'reject'].flatMap(action => ['school', 'logout', 'unmount'].flatMap(change => ['transient', 'stale'].map(error => [action, change, error]))))(
    'suppresses late %s feedback after %s invalidation for %s errors',
    async (action, change, errorKind) => {
      setClerkState({ userId: 'user_a', orgId: 'org_a' })
      mocks.status = proposalStatus()
      mocks.currentDraft = { proposal_id: 77 }
      let rejectRequest
      mocks[action].mockImplementation(() => new Promise((_resolve, reject) => { rejectRequest = reject }))
      const feedback = vi.spyOn(toast, 'error')
      const page = renderPage()
      fireEvent.click(screen.getByRole('button', { name: action === 'approve' ? 'Aprovar teste' : 'Rejeitar teste' }))
      await waitFor(() => expect(mocks[action]).toHaveBeenCalledTimes(1))
      if (change === 'unmount') page.unmount()
      else {
        act(() => setClerkState(change === 'school' ? { orgId: 'org_b' } : { isSignedIn: false, userId: null, orgId: null }))
        page.rerender(<MemoryRouter initialEntries={['/']}><Schedules /></MemoryRouter>)
      }
      await act(async () => {
        rejectRequest(errorKind === 'stale'
          ? { response: { data: { detail: { code: 'proposal_stale' } } } }
          : new Error('late transport failure'))
      })
      expect(feedback).not.toHaveBeenCalled()
      expect(screen.queryByText(/Existem alterações mais recentes/i)).not.toBeInTheDocument()
    },
  )

  it('shows the pending proposal and an update action that requires confirmation', async () => {
    mocks.status = proposalStatus({
      publication_state: 'PUBLISHED',
      active_version_id: 5,
      default_strategy: 'ADAPTIVE_RECOVERY',
    })
    mocks.currentDraft = { proposal_id: 77 }
    mocks.generate.mockResolvedValue({ job: { id: 91 } })

    renderPage()

    expect(screen.getByText('Rever proposta 77')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Atualizar horário' }))
    expect(await screen.findByText(/proposta pendente é substituída/i)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /iniciar gera/i }))

    await waitFor(() => {
      expect(mocks.generate).toHaveBeenCalledWith({
        idempotencyKey: expect.any(String),
        expectedInputRevision: 0,
      })
    })
  })

  it('opens the generation review on the first click and only generates after confirmation', async () => {
    mocks.status = proposalStatus({ pending_proposal: null })
    mocks.generate.mockResolvedValue({ job: { id: 92 } })

    renderPage()

    fireEvent.click(screen.getByRole('button', { name: 'Gerar horário' }))
    expect(await screen.findByText(/toda a escola/i)).toBeInTheDocument()
    expect(mocks.generate).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: /cancelar/i }))
    await waitFor(() => {
      expect(screen.queryByText(/toda a escola/i)).not.toBeInTheDocument()
    })
    expect(mocks.generate).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: 'Gerar horário' }))
    fireEvent.click(await screen.findByRole('button', { name: /iniciar gera/i }))
    await waitFor(() => {
      expect(mocks.generate).toHaveBeenCalledTimes(1)
    })
  })

  it('shows the first generation action when the server allows it', () => {
    mocks.status = proposalStatus({ pending_proposal: null })

    renderPage()

    expect(screen.getByRole('button', { name: 'Gerar horário' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Atualizar horário' })).not.toBeInTheDocument()
  })

  it('explains the missing preferred end date before generation', () => {
    mocks.status = proposalStatus({
      school_year: { preferred_end_date: null },
      pending_proposal: null,
    })

    renderPage()

    expect(screen.queryByRole('button', { name: 'Gerar horário' })).not.toBeInTheDocument()
    expect(screen.getByText(/Defina a data preferencial de fim/i)).toBeInTheDocument()
    expect(mocks.generate).not.toHaveBeenCalled()
  })

  it('shows no message when there is no reason to generate', () => {
    mocks.status = proposalStatus({
      eligibility: { can_generate: false, reasons: [], blocker: null },
      pending_proposal: null,
    })

    renderPage()

    expect(screen.queryByRole('button', { name: 'Gerar horário' })).not.toBeInTheDocument()
    expect(screen.queryByText(/Não existem alterações por aplicar ao horário/)).not.toBeInTheDocument()
  })

  it('explains that lessons or absences awaiting review block a new generation', () => {
    mocks.status = proposalStatus({
      eligibility: { can_generate: false, reasons: [], blocker: 'PENDING_REVIEWS' },
      pending_proposal: null,
    })

    renderPage()

    expect(screen.getByText('Existem aulas ou faltas por rever. Aprove ou rejeite antes de gerar um horário.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Gerar horário' })).not.toBeInTheDocument()
  })

  it('refreshes the state when a generation finishes without a selected view', async () => {
    writeExpiringValue(localStorage, 'hz-schedule-active-job-org-1', '91')
    mocks.status = proposalStatus({ pending_proposal: null })
    mocks.jobData = { status: 'SUCCEEDED' }

    renderPage()

    await waitFor(() => {
      expect(mocks.schedulerStatusRefetch).toHaveBeenCalledOnce()
      expect(mocks.currentDraftRefetch).toHaveBeenCalledOnce()
    })
    expect(mocks.weekRefetch).not.toHaveBeenCalled()
  })

  it('explains how to recover when approval finds a stale proposal', async () => {
    mocks.status = proposalStatus()
    mocks.currentDraft = { proposal_id: 77 }
    mocks.approve.mockRejectedValue({
      response: { data: { detail: { code: 'proposal_stale' } } },
    })

    renderPage()
    fireEvent.click(screen.getByRole('button', { name: 'Aprovar teste' }))

    expect(await screen.findByText(/Existem alterações mais recentes/)).toHaveTextContent(
      'Gere uma nova proposta para continuar.'
    )
  })

  it('blocks generation and shows the shortcut before it starts', () => {
    mocks.status = proposalStatus({ pending_proposal: null })
    mocks.prevalidation = {
      data: {
        status: 'BLOCKED',
        issues: [{
          code: 'NO_ELIGIBLE_ROOM',
          severity: 'BLOCKER',
          message: 'TDESP 10 / Treino Desportivo (27 alunos) sem sala compatível.',
          route: '/rooms',
        }],
      },
      isFetching: false,
      isError: false,
      refetch: vi.fn(),
    }

    renderPage()

    expect(screen.getByRole('button', { name: 'Gerar horário' })).toBeDisabled()
    expect(screen.getByText(/Geração bloqueada antes de começar/)).toBeInTheDocument()
    expect(screen.getByText(/TDESP 10 \/ Treino Desportivo/).closest('a')).toHaveAttribute('href', '/rooms')
  })

  it('keeps generation available with warnings and shows the shortcut', () => {
    mocks.status = proposalStatus({ pending_proposal: null })
    mocks.prevalidation = {
      data: {
        status: 'READY_WITH_WARNINGS',
        issues: [{
          code: 'PENDING_DRAFT',
          severity: 'WARNING',
          message: 'Existe um rascunho pendente.',
          route: '/schedules',
        }],
      },
      isFetching: false,
      isError: false,
      refetch: vi.fn(),
    }

    renderPage()

    expect(screen.getByRole('button', { name: 'Gerar horário' })).toBeEnabled()
    expect(screen.getByText(/Avisos antes de gerar/)).toBeInTheDocument()
  })

  it('lets the administrator dismiss and restore generation warnings', () => {
    mocks.status = proposalStatus({ pending_proposal: null })
    mocks.prevalidation = {
      data: {
        status: 'READY_WITH_WARNINGS',
        issues: [{
          code: 'PENDING_DRAFT',
          severity: 'WARNING',
          message: 'Existe um rascunho pendente.',
          route: '/schedules',
        }],
      },
      isFetching: false,
      isError: false,
      refetch: vi.fn(),
    }

    renderPage()

    expect(screen.getByText('Avisos antes de gerar')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Dispensar avisos' }))

    expect(screen.queryByText('Avisos antes de gerar')).not.toBeInTheDocument()
    const restore = screen.getByRole('button', { name: 'Avisos (1)' })
    expect(restore).toBeInTheDocument()

    fireEvent.click(restore)

    expect(screen.getByText('Avisos antes de gerar')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Avisos (1)' })).not.toBeInTheDocument()
  })

  it('does not let the administrator dismiss generation blockers', () => {
    mocks.status = proposalStatus({ pending_proposal: null })
    mocks.prevalidation = {
      data: {
        status: 'BLOCKED',
        issues: [{
          code: 'NO_ELIGIBLE_ROOM',
          severity: 'BLOCKER',
          message: 'TDESP 10 / Treino Desportivo (27 alunos) sem sala compatível.',
          route: '/rooms',
        }],
      },
      isFetching: false,
      isError: false,
      refetch: vi.fn(),
    }

    renderPage()

    expect(screen.getByText(/Geração bloqueada antes de começar/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Dispensar avisos' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^Avisos \(/ })).not.toBeInTheDocument()
  })

  it('keeps dismissed warnings hidden across remounts until the warning list changes', () => {
    mocks.status = proposalStatus({ pending_proposal: null })
    mocks.prevalidation = {
      data: {
        status: 'READY_WITH_WARNINGS',
        issues: [{
          code: 'PENDING_DRAFT',
          severity: 'WARNING',
          message: 'Existe um rascunho pendente.',
          route: '/schedules',
        }],
      },
      isFetching: false,
      isError: false,
      refetch: vi.fn(),
    }

    const first = renderPage()
    fireEvent.click(screen.getByRole('button', { name: 'Dispensar avisos' }))
    expect(screen.queryByText('Avisos antes de gerar')).not.toBeInTheDocument()
    first.unmount()

    const second = renderPage()
    expect(screen.queryByText('Avisos antes de gerar')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Avisos (1)' })).toBeInTheDocument()
    second.unmount()

    setClerkState({ orgId: null })
    const hydrating = renderPage()
    setClerkState({ orgId: 1 })
    hydrating.rerender(<MemoryRouter initialEntries={['/schedules']}><Schedules /></MemoryRouter>)
    expect(screen.queryByText('Avisos antes de gerar')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Avisos (1)' })).toBeInTheDocument()

    setClerkState({ orgId: 2 })
    hydrating.rerender(<MemoryRouter initialEntries={['/schedules']}><Schedules /></MemoryRouter>)
    expect(screen.getByText('Avisos antes de gerar')).toBeInTheDocument()

    setClerkState({ orgId: 1 })
    hydrating.rerender(<MemoryRouter initialEntries={['/schedules']}><Schedules /></MemoryRouter>)
    expect(screen.queryByText('Avisos antes de gerar')).not.toBeInTheDocument()
    hydrating.unmount()

    mocks.prevalidation = {
      data: {
        status: 'READY_WITH_WARNINGS',
        issues: [{
          code: 'OTHER_WARNING',
          severity: 'WARNING',
          message: 'Outro aviso.',
          route: '/members',
        }],
      },
      isFetching: false,
      isError: false,
      refetch: vi.fn(),
    }
    renderPage()
    expect(screen.getByText('Avisos antes de gerar')).toBeInTheDocument()
  })

  it('offers a retry when the preparation check fails', () => {
    mocks.status = proposalStatus({ pending_proposal: null })
    mocks.prevalidation = { data: null, isFetching: false, isError: true, refetch: vi.fn() }

    renderPage()

    expect(screen.getByRole('button', { name: 'Gerar horário' })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: 'Repetir verificação' }))
    expect(mocks.prevalidation.refetch).toHaveBeenCalled()
  })

  it('explains a refused generation with the room diagnosis and a shortcut', async () => {
    mocks.status = proposalStatus({ pending_proposal: null })
    mocks.generate.mockRejectedValue({
      response: {
        status: 422,
        data: {
          detail: {
            code: 'NO_ELIGIBLE_ROOM',
            reference: 'ROOMREF12345',
            context: {
              room_issues: [{
                class_name: 'TDESP 10',
                subject_name: 'Treino Desportivo',
                required_room_type_name: 'Ginásio',
                required_capacity: 27,
                max_available_capacity: 26,
                reason: 'INSUFFICIENT_CAPACITY',
              }],
            },
          },
        },
      },
    })

    renderPage()
    fireEvent.click(screen.getByRole('button', { name: 'Gerar horário' }))
    fireEvent.click(await screen.findByRole('button', { name: /iniciar gera/i }))

    expect(await screen.findByText(/27 alunos/)).toBeInTheDocument()
    expect(screen.getByText('Abrir Salas')).toHaveAttribute('href', '/rooms')
    expect(screen.getByText('ROOMREF12345')).toBeInTheDocument()
  })

  it('refreshes preparation and scheduler state when the data changed meanwhile', async () => {
    mocks.status = proposalStatus({ pending_proposal: null })
    mocks.generate.mockRejectedValue({
      response: { data: { detail: { code: 'scheduler_state_changed' } } },
    })

    renderPage()
    fireEvent.click(screen.getByRole('button', { name: 'Gerar horário' }))
    fireEvent.click(await screen.findByRole('button', { name: /iniciar gera/i }))

    await waitFor(() => {
      expect(mocks.schedulerStatusRefetch).toHaveBeenCalled()
      expect(mocks.prevalidation.refetch).toHaveBeenCalled()
    })
  })

  it('keeps the view, selection and week in the URL', async () => {
    mocks.status = proposalStatus({ pending_proposal: null })
    mocks.classes = [{ id: 5, name: 'Turma 5' }]
    mocks.teachers = [{ id: 7, name: 'Ana Silva' }]

    renderWithRouter(<><Schedules /><LocationProbe /></>)

    const classSelect = await screen.findByLabelText('Turma')
    expect(classSelect).toHaveDisplayValue('Selecionar turma')
    fireEvent.change(classSelect, { target: { value: '5' } })

    await waitFor(() => {
      expect(searchParams().get('classId')).toBe('5')
      expect(searchParams().get('viewMode')).toBe('class')
      expect(searchParams().get('weekStart')).toBe(getCurrentWeekMonday())
    })

    fireEvent.click(screen.getByRole('button', { name: 'Professor' }))
    await waitFor(() => {
      expect(searchParams().get('viewMode')).toBe('teacher')
      expect(searchParams().get('classId')).toBeNull()
    })

    const teacherSelect = await screen.findByLabelText('Professor')
    expect(teacherSelect).toHaveDisplayValue('Selecionar professor')
    fireEvent.change(teacherSelect, { target: { value: '7' } })
    await waitFor(() => expect(searchParams().get('teacherId')).toBe('7'))

    fireEvent.click(screen.getByRole('button', { name: 'Próxima semana' }))
    await waitFor(() => {
      expect(searchParams().get('weekStart')).toBe(addDays(getCurrentWeekMonday(), 7))
    })
  })

  it('chooses a room and requests its week by room', async () => {
    mocks.status = proposalStatus({ pending_proposal: null })
    mocks.member = {
      teacher_id: null,
      access_status: 'active',
      lifecycle_status: 'active',
      capabilities: ['admin'],
    }
    mocks.rooms = [{ id: 9, name: 'Sala 9' }, { id: 3, name: 'Sala 3' }]

    renderWithRouter(<><Schedules /><LocationProbe /></>)

    fireEvent.click(screen.getByRole('button', { name: 'Sala' }))
    const roomSelect = await screen.findByLabelText('Sala')
    fireEvent.change(roomSelect, { target: { value: '9' } })

    await waitFor(() => {
      expect(searchParams().get('roomId')).toBe('9')
      expect(searchParams().get('viewMode')).toBe('room')
    })
    expect(mocks.weekRequest).toHaveBeenLastCalledWith(null, null, expect.any(String), null, 9)
    expect(mocks.gridProps.mock.lastCall[0]).toMatchObject({ perspective: 'room' })
  })

  it('adds the building name to the room options when the school has several buildings', async () => {
    mocks.status = proposalStatus({ pending_proposal: null })
    mocks.member = {
      teacher_id: null,
      access_status: 'active',
      lifecycle_status: 'active',
      capabilities: ['admin'],
    }
    mocks.buildings = [
      { id: 1, name: 'Edifício Norte' },
      { id: 2, name: 'Edifício Sul' },
      { id: 3, name: 'Piscina', has_own_grid: false },
    ]
    mocks.rooms = [
      { id: 1, name: 'Sala 1', building_id: 1 },
      { id: 2, name: 'Sala 1', building_id: 2 },
      { id: 3, name: 'Tanque', building_id: 3 },
    ]

    renderPage()
    fireEvent.click(screen.getByRole('button', { name: 'Sala' }))
    const roomSelect = await screen.findByLabelText('Sala')

    expect(within(roomSelect).getAllByRole('option').map((option) => option.textContent))
      .toEqual(['Selecionar sala', 'Sala 1, Edifício Norte', 'Sala 1, Edifício Sul', 'Tanque, Piscina'])

    fireEvent.change(roomSelect, { target: { value: '2' } })
    await waitFor(() => expect(mocks.weekGridRequest)
      .toHaveBeenLastCalledWith(expect.any(String), { classId: null, buildingId: 2 }))

    // A place outside the school has no hours of its own: the room keeps the school's.
    fireEvent.change(roomSelect, { target: { value: '3' } })
    await waitFor(() => expect(mocks.weekGridRequest)
      .toHaveBeenLastCalledWith(expect.any(String), { classId: null, buildingId: null }))
  })

  it('opens a room deep link and requests its week by room', async () => {
    mocks.status = proposalStatus({ pending_proposal: null })
    mocks.member = {
      teacher_id: null,
      access_status: 'active',
      lifecycle_status: 'active',
      capabilities: ['admin'],
    }
    mocks.rooms = [{ id: 9, name: 'Sala 9' }]

    renderWithRouter(<><Schedules /><LocationProbe /></>, {
      initialEntries: ['/schedules?roomId=9'],
    })

    expect(await screen.findByLabelText('Sala')).toHaveValue('9')
    await waitFor(() => {
      expect(mocks.weekRequest).toHaveBeenLastCalledWith(null, null, expect.any(String), null, 9)
    })
    expect(mocks.gridProps.mock.lastCall[0]).toMatchObject({ perspective: 'room' })
  })

  it('drops a persisted room that is not part of the current organization', async () => {
    writeExpiringValue(localStorage, 'hz-schedule-view-org-1', {
      viewMode: 'room',
      selectedClassId: '',
      selectedTeacherId: '',
      selectedRoomId: '33',
      weekStart: '2026-09-21',
    })
    mocks.status = proposalStatus({ pending_proposal: null })
    mocks.member = {
      teacher_id: null,
      access_status: 'active',
      lifecycle_status: 'active',
      capabilities: ['admin'],
    }
    mocks.rooms = [1, 2, 3, 4, 5, 6].map((id) => ({ id, name: `Sala ${id}` }))

    renderPage()

    const select = await screen.findByLabelText('Sala')
    await waitFor(() => {
      expect(select).toHaveValue('')
      expect(mocks.weekRequest).toHaveBeenLastCalledWith(null, null, expect.any(String), null)
    })
  })

  it('remembers the chosen room in the saved view', async () => {
    mocks.status = proposalStatus({ pending_proposal: null })
    mocks.member = {
      teacher_id: null,
      access_status: 'active',
      lifecycle_status: 'active',
      capabilities: ['admin'],
    }
    mocks.rooms = [{ id: 9, name: 'Sala 9' }, { id: 3, name: 'Sala 3' }]

    const first = renderWithRouter(<><Schedules /><LocationProbe /></>)
    fireEvent.click(screen.getByRole('button', { name: 'Sala' }))
    fireEvent.change(await screen.findByLabelText('Sala'), { target: { value: '9' } })

    await waitFor(() => {
      expect(readExpiringValue(localStorage, 'hz-schedule-view-org-1')).toMatchObject({
        viewMode: 'room',
        selectedRoomId: '9',
      })
    })

    first.unmount()
    renderPage()

    expect(await screen.findByLabelText('Sala')).toHaveValue('9')
    await waitFor(() => {
      expect(mocks.weekRequest).toHaveBeenLastCalledWith(null, null, expect.any(String), null, 9)
    })
  })

  it('sends no request by room when a non-admin opens a room link', async () => {
    mocks.status = proposalStatus({ pending_proposal: null })
    mocks.member = {
      teacher_id: 7,
      access_status: 'active',
      lifecycle_status: 'active',
      capabilities: ['teacher'],
    }
    mocks.rooms = [{ id: 9, name: 'Sala 9' }]

    renderWithRouter(<><Schedules /><LocationProbe /></>, {
      initialEntries: ['/schedules?roomId=9'],
    })

    await waitFor(() => expect(searchParams().get('viewMode')).toBe('class'))
    const roomCalls = mocks.weekRequest.mock.calls.filter(
      (args) => args.length > 4 && args[4] !== null && args[4] !== undefined,
    )
    expect(roomCalls).toEqual([])
    expect(screen.queryByLabelText('Sala')).not.toBeInTheDocument()
  })

  it('passes the week offers to the grid only while create mode is active', () => {
    mocks.status = proposalStatus({
      publication_state: 'PUBLISHED',
      active_version_id: 5,
      pending_proposal: null,
    })
    mocks.weekOffers = [{
      date: '2027-03-08',
      start_time: '10:30:00',
      end_time: '11:30:00',
      offers: [{ subject_name: 'Matemática', reasons: [] }],
    }]

    renderWithRouter(<Schedules initialClassId="5" persistView={false} />)

    expect(mocks.gridProps.mock.lastCall[0]).toMatchObject({ createMode: false, weekOffers: [] })
    expect(mocks.weekOffersRequest).toHaveBeenLastCalledWith(5, expect.any(String), { enabled: false })

    fireEvent.click(screen.getByRole('button', { name: 'Criar aula' }))

    expect(mocks.gridProps.mock.lastCall[0]).toMatchObject({
      createMode: true,
      weekOffers: mocks.weekOffers,
    })
    expect(mocks.weekOffersRequest).toHaveBeenLastCalledWith(5, expect.any(String), { enabled: true })
    expect(screen.queryByText('Nenhuma hora desta semana aceita uma aula')).not.toBeInTheDocument()
  })

  it('shows the no-possible-hours message and keeps create mode across weeks', () => {
    mocks.status = proposalStatus({
      publication_state: 'PUBLISHED',
      active_version_id: 5,
      pending_proposal: null,
    })
    renderWithRouter(
      <Schedules initialClassId="5" initialWeekStart="2026-09-14" persistView={false} />,
    )

    fireEvent.click(screen.getByRole('button', { name: 'Criar aula' }))

    expect(screen.getByText('Nenhuma hora desta semana aceita uma aula')).toBeInTheDocument()
    expect(mocks.weekOffersRequest).toHaveBeenLastCalledWith(5, '2026-09-14', { enabled: true })

    fireEvent.click(screen.getByRole('button', { name: 'Próxima semana' }))

    expect(mocks.weekOffersRequest).toHaveBeenLastCalledWith(5, '2026-09-21', { enabled: true })
    expect(mocks.gridProps.mock.lastCall[0].createMode).toBe(true)
    expect(screen.getByRole('button', { name: 'Fechar' })).toBeInTheDocument()
    expect(screen.getByText('Nenhuma hora desta semana aceita uma aula')).toBeInTheDocument()
  })

  it('shows a loading status for the week offers and waits before showing the no-hours banner', () => {
    mocks.status = proposalStatus({
      publication_state: 'PUBLISHED',
      active_version_id: 5,
      pending_proposal: null,
    })
    mocks.weekOffersFetching = true
    renderWithRouter(
      <Schedules initialClassId="5" initialWeekStart="2026-09-14" persistView={false} />,
    )

    fireEvent.click(screen.getByRole('button', { name: 'Criar aula' }))

    const header = screen.getByText('Grelha semanal').closest('.card-header')
    expect(within(header).getByRole('status', { name: 'A procurar horas possíveis…' })).toBeInTheDocument()
    expect(screen.queryByText('Nenhuma hora desta semana aceita uma aula')).not.toBeInTheDocument()
  })

  it('keeps create mode when the create dialog is cancelled and leaves it after creating', async () => {
    mocks.status = proposalStatus({
      publication_state: 'PUBLISHED',
      active_version_id: 5,
      pending_proposal: null,
    })
    mocks.classOffers = [{
      assignment_id: 21,
      subject_id: 7,
      subject_name: 'Matemática',
      teacher_name: 'Ana Silva',
      class_names: ['Turma 5'],
      missing_minutes: 60,
      credit_minutes: 60,
      room_id: 4,
      room_name: 'Sala A',
      reasons: [],
      notices: [],
    }]
    renderWithRouter(
      <Schedules initialClassId="5" persistView={false} />,
      { withToaster: true },
    )

    fireEvent.click(screen.getByRole('button', { name: 'Criar aula' }))
    act(() => {
      mocks.gridProps.mock.lastCall[0].onCreateLesson({
        date: '2027-03-08',
        startTime: '10:30',
        endTime: '11:30',
      })
    })
    expect(screen.getByRole('dialog')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Cancelar' }))

    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(screen.getByRole('button', { name: 'Fechar' })).toBeInTheDocument()
    expect(mocks.gridProps.mock.lastCall[0].createMode).toBe(true)

    act(() => {
      mocks.gridProps.mock.lastCall[0].onCreateLesson({
        date: '2027-03-08',
        startTime: '10:30',
        endTime: '11:30',
      })
    })
    mocks.create.mockResolvedValueOnce({ edit_id: 9, lesson: {}, notices: [] })
    fireEvent.click(screen.getByRole('button', { name: 'Criar aula de Matemática' }))

    await waitFor(() => expect(mocks.create).toHaveBeenCalledWith({
      assignment_id: 21,
      date: '2027-03-08',
      start_time: '10:30',
      end_time: '11:30',
      room_id: 4,
    }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(mocks.gridProps.mock.lastCall[0].createMode).toBe(false)
    expect(screen.getByRole('button', { name: 'Criar aula' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Fechar' })).not.toBeInTheDocument()
  })

  it('leaves create mode when previewing a pending proposal', () => {
    mocks.status = proposalStatus({
      publication_state: 'PUBLISHED',
      active_version_id: 5,
      default_strategy: 'ADAPTIVE_RECOVERY',
    })

    renderClassGrid()
    fireEvent.click(screen.getByRole('button', { name: 'Criar aula' }))
    expect(mocks.gridProps.mock.lastCall[0].createMode).toBe(true)
    expect(screen.getByRole('button', { name: 'Fechar' })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Proposta pendente' }))

    expect(mocks.gridProps.mock.lastCall[0].createMode).toBe(false)
    expect(screen.queryByRole('button', { name: 'Criar aula' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Fechar' })).not.toBeInTheDocument()
    expect(mocks.weekOffersRequest).toHaveBeenLastCalledWith(5, expect.any(String), { enabled: false })
  })

  it('offers Criar aula only in the class view', async () => {
    mocks.status = proposalStatus({
      publication_state: 'PUBLISHED',
      active_version_id: 5,
      pending_proposal: null,
    })
    mocks.member = {
      teacher_id: null,
      access_status: 'active',
      lifecycle_status: 'active',
      capabilities: ['admin'],
    }
    mocks.classes = [{ id: 5, name: 'Turma 5' }]
    mocks.rooms = [{ id: 9, name: 'Sala 9' }]

    renderWithRouter(<Schedules initialClassId="5" persistView={false} />)

    await waitFor(() => {
      expect(mocks.gridProps.mock.lastCall[0].onCreateLesson).toEqual(expect.any(Function))
    })
    fireEvent.click(screen.getByRole('button', { name: 'Sala' }))
    fireEvent.change(await screen.findByLabelText('Sala'), { target: { value: '9' } })

    await waitFor(() => {
      expect(mocks.gridProps.mock.lastCall[0]).toMatchObject({ perspective: 'room' })
    })
    expect(mocks.gridProps.mock.lastCall[0].onCreateLesson).toBeUndefined()
  })

  it('does not offer the room view to a teacher without admin', () => {
    mocks.status = proposalStatus({ pending_proposal: null })
    mocks.member = {
      teacher_id: 7,
      access_status: 'active',
      lifecycle_status: 'active',
      capabilities: ['teacher'],
    }

    renderPage()

    expect(screen.getByRole('button', { name: 'Turma' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Sala' })).not.toBeInTheDocument()
  })

  it('opens a class deep link and keeps unrelated query parameters', async () => {
    mocks.status = proposalStatus({ pending_proposal: null })
    mocks.classes = [{ id: 5, name: 'Turma 5' }]

    renderWithRouter(<><Schedules /><LocationProbe /></>, {
      initialEntries: ['/schedules?classId=5&action=new'],
    })

    expect(await screen.findByLabelText('Turma')).toHaveValue('5')
    await waitFor(() => expect(mocks.weekRequest).toHaveBeenLastCalledWith(5, null, expect.any(String), null))
    expect(searchParams().get('action')).toBe('new')
    expect(searchParams().get('classId')).toBe('5')
  })

  it('keeps the persisted class but opens on the current week', async () => {
    writeExpiringValue(localStorage, 'hz-schedule-view-org-1', {
      viewMode: 'class',
      selectedClassId: '5',
      selectedTeacherId: '',
      weekStart: '2026-09-21',
    })
    mocks.status = proposalStatus({ pending_proposal: null })
    mocks.classes = [{ id: 5, name: 'Turma 5' }]

    renderPage()

    expect(await screen.findByLabelText('Turma')).toHaveValue('5')
    expect(mocks.weekRequest).toHaveBeenLastCalledWith(5, null, getCurrentWeekMonday(), null)
  })

  it('drops a persisted class that is not part of the current organization', async () => {
    writeExpiringValue(localStorage, 'hz-schedule-view-org-1', {
      viewMode: 'class',
      selectedClassId: '33',
      selectedTeacherId: '',
      weekStart: '2026-09-21',
    })
    mocks.status = proposalStatus({ pending_proposal: null })
    mocks.classes = [1, 2, 3, 4, 5, 6].map((id) => ({ id, name: `Turma ${id}` }))

    renderPage()

    const select = await screen.findByLabelText('Turma')
    await waitFor(() => expect(select).toHaveValue(''))
  })

  it('shows active deadline authorizations and allows revoking even without a pending draft', async () => {
    mocks.status = proposalStatus({ pending_proposal: null })
    mocks.deadlineAuthorizations = [{
      id: 1,
      school_year_id: 1,
      class_id: 10,
      class_name: '10.º A',
      authorized_by_membership_id: 2,
      authorized_by_name: 'Diretor Pedro',
      authorized_at: '2026-03-10T14:30:00Z',
    }]
    mocks.revokeDeadlineAuthorization.mockResolvedValue(undefined)

    renderPage()

    const list = screen.getByTestId('deadline-authorizations-list')
    expect(list).toHaveTextContent('10.º A')
    expect(list).toHaveTextContent('Diretor Pedro')
    expect(list).not.toHaveTextContent(/invalida a proposta pendente/i)

    fireEvent.click(screen.getByTestId('revoke-authorization-10'))
    await waitFor(() => {
      expect(mocks.revokeDeadlineAuthorization).toHaveBeenCalledWith(10)
    })
  })

  it('surfaces a warning banner when loading deadline authorizations fails', () => {
    mocks.status = proposalStatus({ pending_proposal: null })
    mocks.deadlineAuthorizationsError = true

    renderPage()

    expect(screen.getByTestId('deadline-authorizations-error')).toHaveTextContent(
      /Não foi possível carregar as autorizações de prazo/i,
    )
  })

  it('invokes grant deadline authorizations and shows error toasts when grant or revoke fails', async () => {
    mocks.status = proposalStatus()
    mocks.currentDraft = { proposal_id: 77 }
    mocks.deadlineAuthorizations = [{
      id: 1,
      school_year_id: 1,
      class_id: 10,
      class_name: '10.º A',
      authorized_by_membership_id: 2,
      authorized_by_name: 'Diretor Pedro',
      authorized_at: '2026-03-10T14:30:00Z',
    }]
    const errorToast = vi.spyOn(toast, 'error')
    mocks.grantDeadlineAuthorizations.mockRejectedValueOnce(new Error('grant failed'))
    mocks.revokeDeadlineAuthorization.mockRejectedValueOnce(new Error('revoke failed'))

    renderPage()

    fireEvent.click(screen.getByRole('button', { name: 'Autorizar teste' }))
    await waitFor(() => expect(mocks.grantDeadlineAuthorizations).toHaveBeenCalledWith([10]))
    await waitFor(() => expect(errorToast).toHaveBeenCalledWith('Não foi possível autorizar mais dias.'))

    fireEvent.click(screen.getByRole('button', { name: 'Revogar teste' }))
    await waitFor(() => expect(mocks.revokeDeadlineAuthorization).toHaveBeenCalledWith(10))
    await waitFor(() => expect(errorToast).toHaveBeenCalledWith('Não foi possível retirar a autorização.'))
  })

  it('hides deadline authorization actions when readOnly or tutorial restricts approval', () => {
    mocks.status = proposalStatus()
    mocks.currentDraft = { proposal_id: 77 }
    mocks.deadlineAuthorizations = [{
      id: 1,
      school_year_id: 1,
      class_id: 10,
      class_name: '10.º A',
      authorized_by_membership_id: 2,
      authorized_by_name: 'Diretor Pedro',
      authorized_at: '2026-03-10T14:30:00Z',
    }]

    const view = renderWithRouter(<Schedules readOnly />)
    expect(screen.queryByRole('button', { name: 'Autorizar teste' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Revogar teste' })).toBeNull()

    view.rerender(<MemoryRouter><Schedules allowedActions={['GENERATE_SCHEDULE']} /></MemoryRouter>)
    expect(screen.queryByRole('button', { name: 'Autorizar teste' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Revogar teste' })).toBeNull()
  })

  it('does not request role entries in the class view', () => {
    mocks.status = proposalStatus({ pending_proposal: null })
    renderClassGrid()

    expect(mocks.roleWeekRequest).toHaveBeenLastCalledWith(null, expect.any(String), { enabled: false })
    expect(mocks.gridProps.mock.lastCall[0].roleEntries).toEqual([])
  })

  it('passes teacher role and meeting entries to the grid without changing the lesson slots', async () => {
    mocks.status = proposalStatus({ pending_proposal: null })
    mocks.teachers = [{ id: 7, name: 'Ana Silva' }]
    mocks.roleEntries = [
      { kind: 'protected_role', role_type_name: 'Direção de turma', day_of_week: 0, start_time: '08:00', end_time: '09:00', week: 1 },
      { kind: 'meeting', meeting_id: 3, title: 'Conselho de turma', date: '2026-05-05', day_of_week: 1, start_time: '10:00', end_time: '11:00', week: 1 },
    ]
    mocks.weekLessons = [{ id: 1, lesson_log_status: 'OCCURRENCE' }]
    renderWithRouter(<Schedules />, { initialEntries: ['/schedules?teacherId=7'] })

    await waitFor(() => expect(mocks.gridProps.mock.lastCall?.[0]?.roleEntries).toHaveLength(2))
    expect(mocks.gridProps.mock.lastCall[0].roleEntries).toEqual(mocks.roleEntries)
    expect(mocks.gridProps.mock.lastCall[0].slots).toEqual(mocks.weekLessons)
    expect(mocks.roleWeekRequest).toHaveBeenLastCalledWith(7, expect.any(String), { enabled: true })
  })

  it('does not request role entries while previewing a proposal', async () => {
    mocks.status = proposalStatus({ publication_state: 'PUBLISHED', active_version_id: 5, default_strategy: 'ADAPTIVE_RECOVERY' })
    mocks.teachers = [{ id: 7, name: 'Ana Silva' }]
    renderWithRouter(<Schedules />, { initialEntries: ['/schedules?teacherId=7'] })

    await waitFor(() => expect(mocks.roleWeekRequest).toHaveBeenLastCalledWith(7, expect.any(String), { enabled: true }))
    fireEvent.click(screen.getByRole('button', { name: 'Proposta pendente' }))

    expect(mocks.roleWeekRequest).toHaveBeenLastCalledWith(7, expect.any(String), { enabled: false })
  })

  it('keeps the grid and warns when the role entries fail', async () => {
    mocks.status = proposalStatus({ pending_proposal: null })
    mocks.teachers = [{ id: 7, name: 'Ana Silva' }]
    mocks.rolesError = true
    renderWithRouter(<Schedules />, { initialEntries: ['/schedules?teacherId=7'] })

    await waitFor(() => expect(mocks.gridProps).toHaveBeenCalled())
    expect(screen.getByText('Week grid')).toBeInTheDocument()
    expect(screen.getByText('Não foi possível carregar os cargos e reuniões desta semana.')).toBeInTheDocument()
    expect(mocks.gridProps.mock.lastCall[0].roleEntries).toEqual([])
    expect(mocks.gridProps.mock.lastCall[0].rolesError).toBe(true)
  })

  it('passes the roles loading state to the grid for the teacher view', async () => {
    mocks.status = proposalStatus({ pending_proposal: null })
    mocks.teachers = [{ id: 7, name: 'Ana Silva' }]
    mocks.rolesLoading = true
    renderWithRouter(<Schedules />, { initialEntries: ['/schedules?teacherId=7'] })

    await waitFor(() => expect(mocks.gridProps).toHaveBeenCalled())
    expect(mocks.gridProps.mock.lastCall[0].rolesLoading).toBe(true)
  })

  it('opens Registar falta for the teacher week with today as the first day when the week holds today', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date('2026-03-11T12:00:00'))
    try {
      mocks.status = proposalStatus({ pending_proposal: null })
      mocks.teachers = [{ id: 7, name: 'Ana Silva' }]
      renderWithRouter(<><Schedules /><LocationProbe /></>, {
        initialEntries: ['/schedules?teacherId=7&weekStart=2026-03-09'],
      })

      fireEvent.click(await screen.findByRole('button', { name: 'Registar falta' }))

      const locationText = screen.getByTestId('location-probe').textContent
      expect(locationText.startsWith('/absences?')).toBe(true)
      const params = new URLSearchParams(locationText.split('?')[1])
      expect(params.get('register')).toBe('1')
      expect(params.get('teacher_id')).toBe('7')
      expect(params.get('from')).toBe('2026-03-11')
      expect(params.get('to')).toBe('2026-03-13')
    } finally {
      vi.useRealTimers()
    }
  })

  it('opens Registar falta for the Monday to Friday of a future teacher week', () => {
    mocks.status = proposalStatus({ pending_proposal: null })
    mocks.teachers = [{ id: 7, name: 'Ana Silva' }]
    renderWithRouter(<><Schedules /><LocationProbe /></>, {
      initialEntries: ['/schedules?teacherId=7&weekStart=2026-03-16'],
    })

    fireEvent.click(screen.getByRole('button', { name: 'Registar falta' }))

    const locationText = screen.getByTestId('location-probe').textContent
    expect(locationText.startsWith('/absences?')).toBe(true)
    const params = new URLSearchParams(locationText.split('?')[1])
    expect(params.get('register')).toBe('1')
    expect(params.get('teacher_id')).toBe('7')
    expect(params.get('from')).toBe('2026-03-16')
    expect(params.get('to')).toBe('2026-03-20')
  })

  it('hides Registar falta without a chosen teacher, in the class view, in the tutorial and when read-only', () => {
    mocks.status = proposalStatus({ pending_proposal: null })
    mocks.teachers = [{ id: 7, name: 'Ana Silva' }]

    const noTeacher = renderWithRouter(<Schedules />)
    expect(screen.queryByRole('button', { name: 'Registar falta' })).not.toBeInTheDocument()
    noTeacher.unmount()

    const classView = renderWithRouter(<Schedules />, { initialEntries: ['/schedules?classId=5'] })
    expect(screen.queryByRole('button', { name: 'Registar falta' })).not.toBeInTheDocument()
    classView.unmount()

    const readOnly = renderWithRouter(<Schedules readOnly />, { initialEntries: ['/schedules?teacherId=7'] })
    expect(screen.queryByRole('button', { name: 'Registar falta' })).not.toBeInTheDocument()
    readOnly.unmount()

    renderWithRouter(
      <Schedules allowedActions={['GENERATE_SCHEDULE']} />,
      { initialEntries: ['/schedules?teacherId=7'] },
    )
    expect(screen.queryByRole('button', { name: 'Registar falta' })).not.toBeInTheDocument()
  })
})
