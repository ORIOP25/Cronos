import { fireEvent, render, screen, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import MySchedules from '../pages/MySchedules'

const state = vi.hoisted(() => ({
  sameWeekError: false,
  member: { teacher_id: 7 },
  modalProps: null,
  roleEntries: [],
  rolesError: false,
  rolesLoading: false,
  lessons: [{ id: 'week-a', date: '2026-05-04', timeslot: { day_of_week: 0, start_time: '09:00', end_time: '10:00' } }],
}))

vi.mock('../components/WeekGrid', () => ({
  default: ({ slots, perspective, onOpenOperationalAction, roleEntries = [], rolesLoading = false, rolesError = false }) => (
    <>
      <div
        data-testid="week-grid"
        data-perspective={perspective}
        data-roles-loading={String(Boolean(rolesLoading))}
        data-roles-error={String(Boolean(rolesError))}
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
    data: {
      min_week_start: '2026-05-04',
      week_start_recommended: '2026-05-04',
      hard_end_date: '2026-05-31',
      active_generation_id: 'generation-a',
    },
    isLoading: false,
    isError: false,
  }),
  useWeekSchedule: (_classId, _teacherId, weekStart) => {
    const isSecondWeek = weekStart === '2026-05-11'
    const isError = isSecondWeek || state.sameWeekError
    return {
      data: state.lessons,
      isFetching: state.sameWeekError,
      error: isError
        ? { response: { status: 503, headers: { 'x-request-id': 'REQWEEK123' } } }
        : null,
      refetch: vi.fn(),
    }
  },
}))

describe('MySchedules query-key failures', () => {
  beforeEach(() => {
    state.sameWeekError = false
    state.member = { teacher_id: 7 }
    state.modalProps = null
    state.roleEntries = []
    state.rolesError = false
    state.rolesLoading = false
    state.lessons = [{ id: 'week-a', date: '2026-05-04', timeslot: { day_of_week: 0, start_time: '09:00', end_time: '10:00' } }]
  })

  it('shows the publication status and week navigation without a weekly submission action', () => {
    render(<MySchedules />)
    const week = screen.getByRole('region', { name: 'Horário semanal' })
    expect(within(week).getByText('Horário publicado')).toBeVisible()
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
    render(<MySchedules />)
    fireEvent.click(screen.getByRole('button', { name: 'Abrir aula' }))
    expect(state.modalProps).toMatchObject(expected)
  })

  it('names the class, not the teacher, in each lesson of the grid', () => {
    render(<MySchedules />)
    expect(screen.getByTestId('week-grid')).toHaveAttribute('data-perspective', 'teacher')
  })

  it('retains the lower horizon bound after regrouping the week controls', () => {
    render(<MySchedules />)
    fireEvent.click(screen.getByRole('button', { name: 'Semana anterior' }))
    expect(screen.getByText('Semanas antes de 04/05/2026 estão bloqueadas.')).toBeVisible()
    expect(screen.getByTestId('week-grid')).toHaveTextContent('week-a')
  })

  it('does not show week A data when navigating to failing week B', () => {
    render(<MySchedules />)
    expect(screen.getByTestId('week-grid')).toHaveTextContent('week-a')
    fireEvent.click(screen.getByRole('button', { name: /próxima semana/i }))
    expect(screen.getByText(/não foi possível carregar o seu horário semanal/i)).toBeInTheDocument()
    expect(screen.getByText('REQWEEK123')).toBeInTheDocument()
    expect(screen.queryByTestId('week-grid')).not.toBeInTheDocument()
    expect(screen.queryByText('week-a')).not.toBeInTheDocument()
  })

  it('does not keep stale data visible after a same-week background failure', () => {
    state.sameWeekError = true
    render(<MySchedules />)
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
    render(<MySchedules />)

    expect(screen.getByTestId('week-grid')).toHaveTextContent('week-a')
    const entries = screen.getByTestId('role-entries')
    expect(entries).toHaveTextContent('Cargo Direção de turma')
    expect(entries).toHaveTextContent('Reunião Conselho de turma')
    expect(entries).toHaveTextContent('Cargo Outros')
    expect(screen.getByTestId('week-grid').textContent).toBe('week-a')
  })

  it('keeps the lessons on screen and warns when the role entries fail', () => {
    state.rolesError = true
    render(<MySchedules />)

    expect(screen.getByTestId('week-grid')).toHaveTextContent('week-a')
    expect(screen.getByTestId('week-grid')).toHaveAttribute('data-roles-error', 'true')
    expect(screen.getByText('Não foi possível carregar os cargos e reuniões desta semana.')).toBeInTheDocument()
  })

  it('waits for the roles query before showing the empty week state', () => {
    state.lessons = []
    state.rolesLoading = true
    render(<MySchedules />)

    expect(screen.queryByText('Não existem blocos planeados para a semana selecionada.')).not.toBeInTheDocument()
    expect(screen.getByTestId('week-grid')).toHaveAttribute('data-roles-loading', 'true')
  })

  it('keeps loaded lessons visible while the roles query loads', () => {
    state.rolesLoading = true
    render(<MySchedules />)

    expect(screen.getByTestId('week-grid')).toHaveTextContent('week-a')
    expect(screen.getByTestId('week-grid')).toHaveAttribute('data-roles-loading', 'true')
  })

  it('does not claim the week is empty when the roles query failed and there are no lessons', () => {
    state.lessons = []
    state.rolesError = true
    render(<MySchedules />)

    expect(screen.queryByText('Não existem blocos planeados para a semana selecionada.')).not.toBeInTheDocument()
    expect(screen.getByTestId('week-grid')).toHaveAttribute('data-roles-error', 'true')
    expect(screen.getByText('Não foi possível carregar os cargos e reuniões desta semana.')).toBeInTheDocument()
  })
})
