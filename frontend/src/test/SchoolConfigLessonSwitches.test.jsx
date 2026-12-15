import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import SchoolConfig from '../pages/SchoolConfig'
import { renderWithRouter } from './testUtils'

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
const APPROVAL = 'Aprovação de aulas'

const waitingLesson = {
  kind: 'lesson',
  date: '2026-10-19',
  start_time: '09:00',
  end_time: '09:50',
  class_names: ['10.º TIS'],
  subject_name: 'Programação',
  teacher_name: 'Ana Costa',
}

function openTab() {
  renderWithRouter(<SchoolConfig />)
  fireEvent.click(screen.getByRole('tab', { name: 'Sumários e aprovação' }))
}

describe('SchoolConfig lesson switches', () => {
  let member

  beforeEach(() => {
    vi.clearAllMocks()
    member = { lesson_logs_enabled: true, lesson_approval_enabled: true }
    apiClient.get.mockImplementation((url) => {
      if (url === '/members/me') return Promise.resolve(member)
      if (url === '/school/settings/') return Promise.resolve({})
      return Promise.resolve([])
    })
    apiClient.post.mockImplementation((url, payload) => {
      member = {
        lesson_logs_enabled: payload.lesson_logs_enabled ?? member.lesson_logs_enabled,
        lesson_approval_enabled: payload.lesson_logs_enabled === false
          ? false
          : payload.lesson_approval_enabled ?? member.lesson_approval_enabled,
      }
      return Promise.resolve({ ...member })
    })
  })

  it('starts with both switches on and shows the recommended value of each', async () => {
    openTab()

    expect(await screen.findByRole('checkbox', { name: LOGS })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: APPROVAL })).toBeChecked()
    expect(screen.getAllByText('Recomendado: ligado.')).toHaveLength(2)
  })

  it('turns the lesson logs off and then shows approval off and disabled with the reason', async () => {
    openTab()
    fireEvent.click(await screen.findByRole('checkbox', { name: LOGS }))

    await waitFor(() => expect(apiClient.post).toHaveBeenCalledWith('/school/settings/', { lesson_logs_enabled: false }))
    await waitFor(() => expect(screen.getByRole('checkbox', { name: LOGS })).not.toBeChecked())
    const approval = screen.getByRole('checkbox', { name: APPROVAL })
    expect(approval).not.toBeChecked()
    expect(approval).toBeDisabled()
    expect(screen.getByText('Ligue primeiro os sumários para poder ligar a aprovação de aulas.')).toBeInTheDocument()
  })

  it('shows the saved value at once, before the member is read again', async () => {
    let memberReads = 0
    apiClient.get.mockImplementation((url) => {
      if (url !== '/members/me') return Promise.resolve(url === '/school/settings/' ? {} : [])
      memberReads += 1
      return memberReads === 1 ? Promise.resolve(member) : new Promise(() => {})
    })
    openTab()

    fireEvent.click(await screen.findByRole('checkbox', { name: APPROVAL }))

    await waitFor(() => expect(screen.getByRole('checkbox', { name: APPROVAL })).not.toBeChecked())
  })

  it('turns approval off on its own', async () => {
    openTab()
    fireEvent.click(await screen.findByRole('checkbox', { name: APPROVAL }))

    await waitFor(() => expect(apiClient.post).toHaveBeenCalledWith('/school/settings/', { lesson_approval_enabled: false }))
    await waitFor(() => expect(screen.getByRole('checkbox', { name: APPROVAL })).not.toBeChecked())
    expect(screen.getByRole('checkbox', { name: LOGS })).toBeChecked()
  })

  it('lists the waiting lessons and links to the approvals when turning off is refused', async () => {
    apiClient.post.mockRejectedValueOnce({
      response: {
        status: 409,
        data: { detail: { code: 'lesson_approvals_pending', message: 'Há aulas à espera de aprovação.', context: { pending: [waitingLesson] } } },
      },
    })
    openTab()
    fireEvent.click(await screen.findByRole('checkbox', { name: APPROVAL }))

    const alert = await screen.findByRole('alert')
    expect(within(alert).getByText(/Ainda há aulas à espera de aprovação/)).toBeInTheDocument()
    const item = within(alert).getByRole('listitem')
    expect(item).toHaveTextContent('19/10/2026')
    expect(item).toHaveTextContent('09:00')
    expect(item).toHaveTextContent('10.º TIS')
    expect(item).toHaveTextContent('Programação')
    expect(item).toHaveTextContent('Ana Costa')
    expect(within(alert).getByRole('link', { name: 'Decidir estas aulas' })).toHaveAttribute('href', '/lesson-approvals')
    expect(screen.getByRole('checkbox', { name: APPROVAL })).toBeChecked()
  })
})
