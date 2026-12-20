import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import Progression from '../pages/Progression'
import apiClient from '../apiClient'
import { renderWithRouter } from './testUtils'
import { resetClerkState, setClerkState } from './setup'

vi.mock('../apiClient', () => ({
  default: {
    delete: vi.fn(),
    get: vi.fn(),
    patch: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
  },
}))

function classFixture(overrides = {}) {
  return {
    class_id: 2,
    class_name: '12.º B',
    course_id: 1,
    risk_status: 'DOES_NOT_FIT',
    risk_causes: ['MODULE_WITHOUT_TEACHER'],
    deadline_authorized: false,
    no_school_days: false,
    above_35_hours: false,
    total_minutes: 600,
    executed_minutes: 60,
    remaining_minutes: 540,
    scheduled_minutes: 0,
    missing_minutes: null,
    unplaced_minutes: 0,
    school_days_left: 20,
    weeks_left: 4,
    required_weekly_hours: 3.6508,
    subjects: [
      {
        subject_id: 10,
        subject_name: 'Programação',
        total_minutes: 600,
        executed_minutes: 60,
        remaining_minutes: 540,
        scheduled_minutes: 0,
        missing_minutes: null,
        unplaced_minutes: 0,
        modules: [
          {
            module_id: 100,
            module_name: 'Módulo 1',
            order: 1,
            teacher_id: null,
            teacher_name: null,
            teacher_active: false,
            total_minutes: 600,
            executed_minutes: 60,
            remaining_minutes: 540,
            scheduled_minutes: 0,
            missing_minutes: null,
            unplaced_minutes: 0,
          },
        ],
      },
    ],
    ...overrides,
  }
}

function reportFixture(overrides = {}) {
  return {
    school_year_id: 1,
    today: '2026-05-04',
    preferred_end_date: '2026-06-30',
    hard_end_date: '2026-07-31',
    is_estimate: true,
    classes: [
      classFixture(),
      classFixture({
        class_id: 1,
        class_name: '10.º A',
        risk_status: 'ON_TRACK',
        risk_causes: [],
        missing_minutes: 120,
        required_weekly_hours: 1.5,
        subjects: [],
      }),
    ],
    teachers: [
      {
        teacher_id: 5,
        teacher_name: 'Ana Silva',
        total_minutes: 600,
        executed_minutes: 120,
        remaining_minutes: 480,
        required_weekly_hours: 24,
        above_35_hours: false,
        class_ids: [1, 2],
      },
    ],
    ...overrides,
  }
}

function mockApi(report) {
  apiClient.get.mockImplementation((url) => {
    if (url === '/progression') return Promise.resolve(report)
    if (url === '/scheduler/deadline-authorizations') return Promise.resolve({ items: [] })
    if (url === '/scheduler/status') return Promise.resolve({ pending_proposal: null })
    return Promise.reject(new Error(`Unexpected GET ${url}`))
  })
  apiClient.post.mockImplementation((url, body) => {
    if (url !== '/scheduler/deadline-authorizations') {
      return Promise.reject(new Error(`Unexpected POST ${url}`))
    }
    for (const classItem of report.classes) {
      if (body.class_ids.includes(classItem.class_id)) classItem.deadline_authorized = true
    }
    return Promise.resolve({
      items: body.class_ids.map((classId) => ({
        class_id: classId,
        class_name: '12.º B',
        authorized_by_name: 'Test User',
      })),
    })
  })
  apiClient.delete.mockResolvedValue(null)
}

describe('Progressão page', () => {
  beforeEach(() => {
    resetClerkState()
    setClerkState({ orgId: 'org-a', isSignedIn: true, isLoaded: true })
    vi.clearAllMocks()
  })

  it('shows the estimate notice and lists classes at risk first with words and a one-decimal pace', async () => {
    mockApi(reportFixture())
    renderWithRouter(<Progression />)

    expect(await screen.findByText(
      'Ainda não há horário publicado. Estes valores são uma estimativa.',
    )).toBeInTheDocument()
    const toggles = screen.getAllByTestId(/^expand-class-/)
    expect(toggles.map((button) => button.textContent)).toEqual(['12.º B', '10.º A'])
    expect(screen.getByText('Não cabe')).toBeInTheDocument()
    expect(screen.getByText('Acaba a tempo')).toBeInTheDocument()
    expect(screen.getByText('Módulo sem professor')).toBeInTheDocument()
    expect(screen.getByText('3,7 h/sem')).toBeInTheDocument()
    expect(screen.getByText(/Em falta: 2,0 h/)).toBeInTheDocument()
  })

  it('shows Sem dias letivos instead of an infinite pace when no school days remain', async () => {
    mockApi(reportFixture({
      classes: [classFixture({
        risk_status: 'DOES_NOT_FIT',
        risk_causes: ['NO_SCHOOL_DAYS'],
        no_school_days: true,
        required_weekly_hours: null,
        school_days_left: 0,
        weeks_left: 0,
      })],
      teachers: [],
    }))
    const { container } = renderWithRouter(<Progression />)

    await screen.findByTestId('expand-class-2')
    expect(screen.getAllByText('Sem dias letivos').length).toBeGreaterThan(0)
    expect(container.textContent).not.toMatch(/NaN|Infinity|undefined/)
  })

  it('marks a pace above 35 hours per week without changing the risk word', async () => {
    mockApi(reportFixture({
      classes: [classFixture({
        risk_status: 'NEEDS_EXTENSION',
        risk_causes: [],
        above_35_hours: true,
        required_weekly_hours: 40,
      })],
      teachers: [],
    }))
    renderWithRouter(<Progression />)

    await screen.findByTestId('expand-class-2')
    expect(screen.getByText('Acima de 35 h/sem')).toBeInTheDocument()
    expect(screen.getByText('Precisa de mais dias')).toBeInTheDocument()
  })

  it('expands a class on click to show its subjects and modules', async () => {
    const user = userEvent.setup()
    mockApi(reportFixture())
    renderWithRouter(<Progression />)

    const toggle = await screen.findByTestId('expand-class-2')
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByText('Módulo 1')).not.toBeInTheDocument()
    await user.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByText('Módulo 1')).toBeInTheDocument()
    expect(screen.getByText('Sem professor')).toBeInTheDocument()
    await user.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByText('Módulo 1')).not.toBeInTheDocument()
  })

  it('lists teacher totals in the Professores tab', async () => {
    const user = userEvent.setup()
    mockApi(reportFixture())
    renderWithRouter(<Progression />)

    await screen.findByTestId('expand-class-2')
    await user.click(screen.getByRole('tab', { name: /Professores/i }))
    const row = await screen.findByTestId('progression-teacher-5')
    expect(row).toHaveTextContent('Ana Silva')
    expect(row).toHaveTextContent('10,0 h')
    expect(row).toHaveTextContent('24,0 h/sem')
    expect(screen.queryByTestId('expand-class-2')).not.toBeInTheDocument()
  })

  it('authorizes more days for a class at risk with the class id payload', async () => {
    const user = userEvent.setup()
    mockApi(reportFixture())
    renderWithRouter(<Progression />)

    const authorize = await screen.findByTestId('authorize-class-2')
    expect(screen.queryByTestId('authorize-class-1')).not.toBeInTheDocument()
    await user.click(authorize)
    await waitFor(() => expect(apiClient.post).toHaveBeenCalledWith(
      '/scheduler/deadline-authorizations',
      { class_ids: [2] },
    ))
    expect(await screen.findByText('Mais dias autorizados')).toBeInTheDocument()
  })
})
