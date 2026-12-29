import { fireEvent, screen, within } from '@testing-library/react'
import { useLocation } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import MySchedules from '../pages/MySchedules'
import { renderWithRouter } from './testUtils'

const state = vi.hoisted(() => ({
  sameWeekError: false,
  isLoadingWeek: false,
  isFetchingWeek: false,
  isLoadingHorizon: false,
  member: { teacher_id: 7 },
  modalProps: null,
  roleEntries: [],
  rolesError: false,
  rolesLoading: false,
  publicationEnabled: false,
  publishedUntil: null,
  lessons: [{ id: 'week-a', date: '2026-05-04', timeslot: { day_of_week: 0, start_time: '09:00', end_time: '10:00' } }],
}))

vi.mock('../components/WeekGrid', () => ({
  default: ({
    slots,
    perspective,
    isLoading = false,
    fitViewport = false,
    onOpenOperationalAction,
    roleEntries = [],
    rolesLoading = false,
    rolesError = false,
    publishedUntil = null,
  }) => (
    <>
      <div
        data-testid="week-grid"
        data-perspective={perspective}
        data-loading={String(Boolean(isLoading))}
        data-fit-viewport={String(Boolean(fitViewport))}
        data-roles-loading={String(Boolean(rolesLoading))}
        data-roles-error={String(Boolean(rolesError))}
        data-published-until={publishedUntil ?? undefined}
      >
        {slots.map((slot) => slot.id).join(',')}
      </div>
      <div data-testid="role-entries">
        {roleEntries.map((entry, index) => (
          <span key={index}>{entry.kind === 'meeting' ? `Reunião ${entry.title}` : `Cargo ${entry.role_type_name}`}</span>
        ))}
      </div>
      <button type="button" onClick={() => onOpenOperationalAction(slots[0])}>Abrir aula</button>
    </>
  ),
}))
vi.mock('../components/LessonLogModal', () => ({ default: (props) => { state.modalProps = props; return null } }))
vi.mock('../features/members/data', () => ({ useCurrentMember: () => ({ data: state.member }) }))
vi.mock('../features/roles/data', () => ({
  useTeacherRoleWeek: () => ({
    data: state.rolesError ? undefined : { teacher_id: 7, week_start: '2026-05-04', week: 1, entries: state.roleEntries },
    isError: state.rolesError,
    isLoading: state.rolesLoading,
  }),
}))
vi.mock('../features/catalog/data', () => ({
  useBuildings: () => ({ data: [] }),
  useTimeslots: () => ({ data: [] }),
  useWeekGridVersions: () => ({ data: null }),
}))
vi.mock('../features/scheduling/data', () => ({
  useTeacherScheduleHorizon: () => ({
    data: state.isLoadingHorizon ? undefined : {
      min_week_start: '2026-05-04',
      week_start_recommended: '2026-05-04',
      hard_end_date: '2026-05-31',
      active_generation_id: 'generation-a',
      publish_by_periods_enabled: state.publicationEnabled,
      published_until: state.publishedUntil,
    },
    isLoading: state.isLoadingHorizon,
    isError: false,
  }),
  useWeekSchedule: (_classId, _teacherId, weekStart) => {
    const isSecondWeek = weekStart === '2026-05-11'
    const isError = isSecondWeek || state.sameWeekError
    return {
      data: state.lessons,
      isLoading: state.isLoadingWeek,
      isFetching: state.isFetchingWeek || state.sameWeekError,
      error: isError
        ? { response: { status: 503, headers: { 'x-request-id': 'REQWEEK123' } } }
        : null,
      refetch: vi.fn(),
    }
  },
}))

function LocationProbe() {
  const location = useLocation()
  return <output data-testid="location-search">{location.search}</output>
}

function renderMySchedules(initialEntry = '/my-schedules') {
  return renderWithRouter(
    <>
      <MySchedules />
      <LocationProbe />
    </>,
    { initialEntries: [initialEntry] },
  )
}

describe('MySchedules query-key failures', () => {
  beforeEach(() => {
    state.sameWeekError = false
    state.isLoadingWeek = false
    state.isFetchingWeek = false
    state.isLoadingHorizon = false
    state.member = { teacher_id: 7 }
    state.modalProps = null
    state.roleEntries = []
    state.rolesError = false
    state.rolesLoading = false
    state.publicationEnabled = false
    state.publishedUntil = null
    state.lessons = [{ id: 'week-a', date: '2026-05-04', timeslot: { day_of_week: 0, start_time: '09:00', end_time: '10:00' } }]
  })

  it('shows the loaded schedule grid and week navigation without the always-on published badge or weekly submission action', () => {
    renderMySchedules()
    const week = screen.getByRole('region', { name: 'Horário semanal' })
    expect(within(week).queryByText('Horário publicado')).not.toBeInTheDocument()
    expect(within(week).getByTestId('week-grid')).toHaveAttribute('data-fit-viewport', 'true')
    const navigation = within(week).getByRole('group', { name: 'Navegar entre semanas' })
    expect(within(navigation).getAllByRole('button')).toHaveLength(3)
    expect(within(week).queryByRole('button', { name: 'Submeter semana' })).not.toBeInTheDocument()
  })

  it.each([
    [{ teacher_id: 7 }, { lessonLogsEnabled: true, lessonApprovalEnabled: true }],
    [{ teacher_id: 7, lesson_approval_enabled: false }, { lessonLogsEnabled: true, lessonApprovalEnabled: false }],
    [{ teacher_id: 7, lesson_logs_enabled: false, lesson_approval_enabled: false }, { lessonLogsEnabled: false, lessonApprovalEnabled: false }],
  ])('tells the lesson modal which switches the school has (%j)', (member, expected) => {
    state.member = member
    renderMySchedules()
    fireEvent.click(screen.getByRole('button', { name: 'Abrir aula' }))
    expect(state.modalProps).toMatchObject(expected)
  })

  it('names the class, not the teacher, in each lesson of the grid', () => {
    renderMySchedules()
    expect(screen.getByTestId('week-grid')).toHaveAttribute('data-perspective', 'teacher')
  })

  it('retains the lower horizon bound after regrouping the week controls', () => {
    renderMySchedules()
    fireEvent.click(screen.getByRole('button', { name: 'Semana anterior' }))
    expect(screen.getByText('Semanas antes de 04/05/2026 estão bloqueadas.')).toBeVisible()
    expect(screen.getByTestId('week-grid')).toHaveTextContent('week-a')
  })

  it('does not show week A data when navigating to failing week B', () => {
    renderMySchedules()
    expect(screen.getByTestId('week-grid')).toHaveTextContent('week-a')
    fireEvent.click(screen.getByRole('button', { name: /próxima semana/i }))
    expect(screen.getByText(/não foi possível carregar o seu horário semanal/i)).toBeInTheDocument()
    expect(screen.getByText('REQWEEK123')).toBeInTheDocument()
    expect(screen.queryByTestId('week-grid')).not.toBeInTheDocument()
    expect(screen.queryByText('week-a')).not.toBeInTheDocument()
  })

  it('does not keep stale data visible after a same-week background failure', () => {
    state.sameWeekError = true
    renderMySchedules()
    expect(screen.getByText(/não foi possível carregar o seu horário semanal/i)).toBeInTheDocument()
    expect(screen.queryByTestId('week-grid')).not.toBeInTheDocument()
    expect(screen.queryByText('week-a')).not.toBeInTheDocument()
  })

  it('shows role and meeting entries separately and keeps the lesson slots unchanged', () => {
    state.roleEntries = [
      { kind: 'protected_role', role_type_name: 'Direção de turma', day_of_week: 0, start_time: '08:00', end_time: '09:00', week: 1 },
      { kind: 'meeting', meeting_id: 3, title: 'Conselho de turma', date: '2026-05-05', day_of_week: 1, start_time: '10:00', end_time: '11:00', week: 1 },
      { kind: 'role', role_type_name: 'Outros', day_of_week: 2, start_time: '11:00', end_time: '12:00', week: 1 },
    ]
    renderMySchedules()

    expect(screen.getByTestId('week-grid')).toHaveTextContent('week-a')
    const entries = screen.getByTestId('role-entries')
    expect(entries).toHaveTextContent('Cargo Direção de turma')
    expect(entries).toHaveTextContent('Reunião Conselho de turma')
    expect(entries).toHaveTextContent('Cargo Outros')
    expect(screen.getByTestId('week-grid').textContent).toBe('week-a')
  })

  it('keeps the lessons on screen and warns when the role entries fail', () => {
    state.rolesError = true
    renderMySchedules()

    expect(screen.getByTestId('week-grid')).toHaveTextContent('week-a')
    expect(screen.getByTestId('week-grid')).toHaveAttribute('data-roles-error', 'true')
    expect(screen.getByText('Não foi possível carregar os cargos e reuniões desta semana.')).toBeInTheDocument()
  })

  it('waits for the roles query before showing the empty week state', () => {
    state.lessons = []
    state.rolesLoading = true
    renderMySchedules()

    expect(screen.queryByText('Não existem blocos planeados para a semana selecionada.')).not.toBeInTheDocument()
    expect(screen.getByTestId('week-grid')).toHaveAttribute('data-roles-loading', 'true')
  })

  it('keeps loaded lessons visible while the roles query loads', () => {
    state.rolesLoading = true
    renderMySchedules()

    expect(screen.getByTestId('week-grid')).toHaveTextContent('week-a')
    expect(screen.getByTestId('week-grid')).toHaveAttribute('data-roles-loading', 'true')
  })

  it('does not claim the week is empty when the roles query failed and there are no lessons', () => {
    state.lessons = []
    state.rolesError = true
    renderMySchedules()

    expect(screen.queryByText('Não existem blocos planeados para a semana selecionada.')).not.toBeInTheDocument()
    expect(screen.getByTestId('week-grid')).toHaveAttribute('data-roles-error', 'true')
    expect(screen.getByText('Não foi possível carregar os cargos e reuniões desta semana.')).toBeInTheDocument()
  })

  it('persists the selected week in the ?week= query parameter and reads it on mount', () => {
    renderMySchedules('/my-schedules?week=2026-05-18')
    expect(screen.getByText(/18\/05/)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Próxima semana' }))
    expect(screen.getByTestId('location-search')).toHaveTextContent('?week=2026-05-25')
  })

  it('keeps the loaded grid visible during background refetches (uses isLoading, not isFetching)', () => {
    state.isFetchingWeek = true
    state.isLoadingWeek = false
    renderMySchedules()

    const grid = screen.getByTestId('week-grid')
    expect(grid).toHaveAttribute('data-loading', 'false')
    expect(grid).toHaveTextContent('week-a')
  })

  it('shows no lessons and the published day for a teacher week after the published day', () => {
    state.publicationEnabled = true
    state.publishedUntil = '2026-05-03'
    renderMySchedules()

    expect(screen.getByText('Publicado até 03/05/2026')).toBeInTheDocument()
    expect(screen.queryByTestId('week-grid')).not.toBeInTheDocument()
    expect(screen.queryByText('week-a')).not.toBeInTheDocument()
  })

  it('says the timetable is not published yet when nothing was published', () => {
    state.publicationEnabled = true
    state.publishedUntil = null
    state.roleEntries = [
      { kind: 'meeting', meeting_id: 3, title: 'Conselho de turma', date: '2026-05-05', day_of_week: 1, start_time: '10:00', end_time: '11:00', week: 1 },
    ]
    renderMySchedules()

    expect(screen.getByText('O horário ainda não foi publicado.')).toBeInTheDocument()
    expect(screen.queryByTestId('week-grid')).not.toBeInTheDocument()
    expect(screen.queryByText('Reunião Conselho de turma')).not.toBeInTheDocument()
  })

  it('shows the published days and notes the rest of a partly published week', () => {
    state.member = { teacher_id: 7, access_status: 'active', lifecycle_status: 'active', capabilities: ['teacher'] }
    state.publicationEnabled = true
    state.publishedUntil = '2026-05-06'
    state.lessons = [
      { id: 'week-a', date: '2026-05-04', timeslot: { day_of_week: 0, start_time: '09:00', end_time: '10:00' } },
      { id: 'week-late', date: '2026-05-08', timeslot: { day_of_week: 4, start_time: '09:00', end_time: '10:00' } },
    ]
    renderMySchedules()

    expect(screen.getByTestId('week-grid')).toHaveTextContent('week-a')
    expect(screen.getByTestId('week-grid')).not.toHaveTextContent('week-late')
    expect(screen.getByTestId('week-grid')).toHaveAttribute('data-published-until', '2026-05-06')
    expect(screen.getByText(
      'Publicado até 06/05/2026. Os dias seguintes ainda não estão publicados.',
    )).toBeInTheDocument()
  })

  it('shows every lesson and role to a member who is direction and teacher before publication', () => {
    state.member = {
      teacher_id: 7,
      access_status: 'active',
      lifecycle_status: 'active',
      capabilities: ['admin', 'teacher'],
    }
    state.publicationEnabled = true
    state.publishedUntil = '2026-05-03'
    state.roleEntries = [
      { kind: 'meeting', meeting_id: 3, title: 'Conselho de turma', date: '2026-05-07', day_of_week: 3, start_time: '10:00', end_time: '11:00', week: 1 },
    ]
    state.lessons = [
      { id: 'week-a', date: '2026-05-04', timeslot: { day_of_week: 0, start_time: '09:00', end_time: '10:00' } },
      { id: 'week-late', date: '2026-05-08', timeslot: { day_of_week: 4, start_time: '09:00', end_time: '10:00' } },
    ]
    renderMySchedules()

    const grid = screen.getByTestId('week-grid')
    expect(grid).toHaveTextContent('week-a')
    expect(grid).toHaveTextContent('week-late')
    expect(grid).not.toHaveAttribute('data-published-until')
    expect(screen.getByTestId('role-entries')).toHaveTextContent('Reunião Conselho de turma')
    expect(screen.queryByText(/Publicado até/)).not.toBeInTheDocument()
  })

  it('uses StatePanel for horizon loading and empty week states', () => {
    state.isLoadingHorizon = true
    const first = renderMySchedules()
    expect(document.querySelector('.state-panel--loading')).not.toBeNull()
    first.unmount()

    state.isLoadingHorizon = false
    state.lessons = []
    renderMySchedules()
    expect(document.querySelector('.state-panel--empty')).not.toBeNull()
    expect(screen.getByText('Não existem blocos planeados para a semana selecionada.')).toBeInTheDocument()
  })
})
