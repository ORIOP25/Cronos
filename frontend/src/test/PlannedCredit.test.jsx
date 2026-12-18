import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import LessonLogModal from '../components/LessonLogModal'
import WeekGrid from '../components/WeekGrid'
import SchoolConfig from '../pages/SchoolConfig'
import { renderWithRouter } from './testUtils'

vi.mock('../features/operations/data', () => ({
  useUpsertLessonLog: () => ({ isPending: false, mutateAsync: vi.fn() }),
}))

vi.mock('../apiClient', () => ({
  default: {
    get: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
    delete: vi.fn(),
    interceptors: { request: { use: vi.fn() }, response: { use: vi.fn() } },
    defaults: { withCredentials: true },
  },
  setClerkTokenGetter: vi.fn(),
}))

import apiClient from '../apiClient'

const LOGS = 'Sumários no Cronos'

function creditRefusal(context) {
  return {
    response: {
      status: 409,
      data: { detail: { code: 'lesson_credit_confirmation_required', message: 'Confirme.', context } },
    },
  }
}

function openTab() {
  renderWithRouter(<SchoolConfig />)
  fireEvent.click(screen.getByRole('tab', { name: 'Sumários e aprovação' }))
}

describe('turning the lesson logs off with past lessons to count', () => {
  let member

  beforeEach(() => {
    vi.clearAllMocks()
    member = { lesson_logs_enabled: true, lesson_approval_enabled: true }
    apiClient.get.mockImplementation((url) => {
      if (url === '/members/me') return Promise.resolve({ ...member })
      if (url === '/school/settings/') return Promise.resolve({})
      return Promise.resolve([])
    })
  })

  it('asks before counting the lessons, and counts them only after the confirmation', async () => {
    apiClient.post
      .mockRejectedValueOnce(creditRefusal({ lessons: 3, minutes: 150 }))
      .mockImplementationOnce(() => {
        member = { lesson_logs_enabled: false, lesson_approval_enabled: false }
        return Promise.resolve({ ...member })
      })
    openTab()
    fireEvent.click(await screen.findByRole('checkbox', { name: LOGS }))

    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText('3 aulas passadas vão contar como dadas, num total de 2 h 30 min.')).toBeInTheDocument()
    expect(apiClient.post).toHaveBeenCalledTimes(1)

    fireEvent.click(within(dialog).getByRole('button', { name: 'Desligar e contar as aulas' }))

    await waitFor(() => expect(apiClient.post).toHaveBeenLastCalledWith('/school/settings/', {
      lesson_logs_enabled: false,
      confirm_lesson_credit: true,
    }))
    await waitFor(() => expect(screen.getByRole('checkbox', { name: LOGS })).not.toBeChecked())
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  })

  it('says one lesson in the singular', async () => {
    apiClient.post.mockRejectedValueOnce(creditRefusal({ lessons: 1, minutes: 50 }))
    openTab()
    fireEvent.click(await screen.findByRole('checkbox', { name: LOGS }))

    expect(await screen.findByText('1 aula passada vai contar como dada, num total de 50 min.')).toBeInTheDocument()
  })

  it('keeps the switch on and saves nothing when the school cancels', async () => {
    apiClient.post.mockRejectedValueOnce(creditRefusal({ lessons: 2, minutes: 100 }))
    openTab()
    fireEvent.click(await screen.findByRole('checkbox', { name: LOGS }))
    const dialog = await screen.findByRole('dialog')

    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancelar' }))

    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(apiClient.post).toHaveBeenCalledTimes(1)
    expect(screen.getByRole('checkbox', { name: LOGS })).toBeChecked()
  })

  it('shows any other refusal as an error and opens no confirmation', async () => {
    apiClient.post.mockRejectedValueOnce({
      response: { status: 409, data: { detail: { code: 'conflict', message: 'Não foi possível guardar agora.' } } },
    })
    openTab()
    fireEvent.click(await screen.findByRole('checkbox', { name: LOGS }))

    expect(await screen.findByRole('alert')).toHaveTextContent('Atualize a página e tente novamente.')
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })
})

const baseSlot = {
  date: '2025-09-16',
  lesson_log_status: 'COMPLETED',
  lesson_log_summary: '',
  lesson_log_notes: '',
  timeslot: { start_time: '08:30:00', end_time: '09:20:00' },
  subject: { id: 1, name: 'Programação' },
  class_info: { id: 1, name: '10TIS' },
  teacher: { id: 4, name: 'Ana Costa' },
  scheduler_lesson_id: 2,
  is_past: true,
}

describe('a lesson counted automatically', () => {
  it('is labelled in the lesson dialog for the teacher and for the administrator', () => {
    const { unmount } = render(<LessonLogModal onClose={vi.fn()} slot={{ ...baseSlot, counted_automatically: true }} />)
    expect(screen.getByText('Contada automaticamente')).toBeInTheDocument()
    expect(screen.queryByText('Aula aprovada.')).not.toBeInTheDocument()
    unmount()

    render(<LessonLogModal onClose={vi.fn()} isAdmin slot={{ ...baseSlot, counted_automatically: true }} />)
    expect(screen.getByText('Contada automaticamente')).toBeInTheDocument()
    expect(screen.queryByText(/Aula registada/)).not.toBeInTheDocument()
  })

  it('keeps the usual text for a lesson a teacher recorded', () => {
    render(<LessonLogModal onClose={vi.fn()} slot={{ ...baseSlot, counted_automatically: false }} />)

    expect(screen.getByText('Aula aprovada.')).toBeInTheDocument()
    expect(screen.queryByText('Contada automaticamente')).not.toBeInTheDocument()
  })

  it('still offers the absence to a teacher and to the administration when the server allows it', () => {
    const counted = { ...baseSlot, counted_automatically: true, can_create_occurrence: true }
    const { unmount } = render(<LessonLogModal onClose={vi.fn()} slot={counted} />)
    expect(screen.getByRole('button', { name: /criar ocorrência/i })).toBeEnabled()
    unmount()

    const admin = render(<LessonLogModal onClose={vi.fn()} isAdmin slot={counted} />)
    expect(screen.getByRole('button', { name: /criar ocorrência/i })).toBeEnabled()
    admin.unmount()

    render(<LessonLogModal onClose={vi.fn()} slot={{ ...counted, can_create_occurrence: false }} />)
    expect(screen.queryByRole('button', { name: /criar ocorrência/i })).not.toBeInTheDocument()
  })

  it('offers no absence on an approved lesson that a teacher recorded', () => {
    render(<LessonLogModal onClose={vi.fn()} slot={{ ...baseSlot, counted_automatically: false, can_create_occurrence: true }} />)

    expect(screen.queryByRole('button', { name: /criar ocorrência/i })).not.toBeInTheDocument()
  })

  it('shows a late absence in the week grid, not the automatic label', () => {
    const timeslot = { id: 9, day_of_week: 0, start_time: '08:30', end_time: '09:20' }
    const slot = { ...baseSlot, date: '2026-04-20', timeslot, lesson_log_status: 'OCCURRENCE', counted_automatically: true }
    render(<WeekGrid slots={[slot]} isLoading={false} baseTimeslots={[timeslot]} weekStart="2026-04-20" />)

    expect(screen.queryByText('Contada automaticamente')).not.toBeInTheDocument()
  })

  it('is labelled in the week grid instead of Concluído', () => {
    const timeslot = { id: 9, day_of_week: 0, start_time: '08:30', end_time: '09:20' }
    const slot = { ...baseSlot, date: '2026-04-20', timeslot, counted_automatically: true }
    render(<WeekGrid slots={[slot]} isLoading={false} baseTimeslots={[timeslot]} weekStart="2026-04-20" />)

    expect(screen.getAllByText('Contada automaticamente').length).toBeGreaterThan(0)
    expect(screen.queryByText('Concluído')).not.toBeInTheDocument()
  })
})
