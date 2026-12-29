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

const SWITCH = 'Publicar por períodos'

function publication(overrides = {}) {
  return {
    enabled: false,
    published_until: null,
    proposed_until: '2027-04-04',
    min_withdraw_date: '2027-03-14',
    max_publish_date: '2027-05-02',
    can_publish: true,
    limit_reason: null,
    pending_absences_in_period: 0,
    unplaced_minutes_in_year: 0,
    ...overrides,
  }
}

function openTab() {
  renderWithRouter(<SchoolConfig />)
  fireEvent.click(screen.getByRole('tab', { name: SWITCH }))
}

describe('SchoolConfig publication option', () => {
  let state

  beforeEach(() => {
    vi.clearAllMocks()
    state = publication()
    apiClient.get.mockImplementation((url) => {
      if (url === '/members/me') return Promise.resolve({})
      if (url === '/school/settings/') return Promise.resolve({})
      if (url === '/scheduler/publication') return Promise.resolve({ ...state })
      return Promise.resolve([])
    })
    apiClient.put.mockImplementation((url, payload) => {
      if (url === '/scheduler/publication/settings') {
        state = { ...state, enabled: payload.enabled }
        return Promise.resolve({ ...state })
      }
      return Promise.resolve(payload)
    })
  })

  it('shows the tab title once above the switch and gives the section its own heading', async () => {
    openTab()

    await screen.findByRole('checkbox', { name: SWITCH })
    expect(screen.getAllByRole('heading', { name: SWITCH })).toHaveLength(1)
    expect(screen.getByRole('heading', { name: 'Visibilidade do horário' })).toBeInTheDocument()
  })

  it('shows the switch off and explains what the option does', async () => {
    openTab()

    const toggle = await screen.findByRole('checkbox', { name: SWITCH })
    expect(toggle).not.toBeChecked()
    expect(screen.getByText(
      'Com a opção desligada, todo o ano fica visível como hoje. Ligada, professores, alunos e links públicos veem só até ao último dia publicado.',
    )).toBeInTheDocument()
    expect(screen.queryByText(/proteg/i)).not.toBeInTheDocument()
  })

  it('turns the option on and saves it at once', async () => {
    openTab()

    fireEvent.click(await screen.findByRole('checkbox', { name: SWITCH }))

    await waitFor(() => expect(apiClient.put).toHaveBeenCalledWith(
      '/scheduler/publication/settings',
      { enabled: true },
    ))
    await waitFor(() => expect(screen.getByRole('checkbox', { name: SWITCH })).toBeChecked())
  })

  it('asks for confirmation before turning the option off', async () => {
    state = publication({ enabled: true, published_until: '2027-03-14' })
    openTab()

    const toggle = await screen.findByRole('checkbox', { name: SWITCH })
    expect(toggle).toBeChecked()
    fireEvent.click(toggle)

    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText('O ano inteiro fica visível para professores, alunos e links públicos.')).toBeInTheDocument()
    expect(apiClient.put).not.toHaveBeenCalled()

    fireEvent.click(within(dialog).getByRole('button', { name: 'Desligar' }))

    await waitFor(() => expect(apiClient.put).toHaveBeenCalledWith(
      '/scheduler/publication/settings',
      { enabled: false },
    ))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    await waitFor(() => expect(screen.getByRole('checkbox', { name: SWITCH })).not.toBeChecked())
  })

  it.each([
    ['publication_generation_active', 'Aguarde que a geração termine.'],
    ['publication_proposal_pending', 'Aprove ou rejeite primeiro a proposta.'],
  ])('shows the server refusal %s in plain Portuguese', async (code, message) => {
    apiClient.put.mockRejectedValueOnce({
      response: {
        status: 409,
        data: { detail: { code, message: 'server text' } },
      },
    })
    openTab()
    fireEvent.click(await screen.findByRole('checkbox', { name: SWITCH }))

    const alert = await screen.findByRole('alert')
    expect(within(alert).getByText(message)).toBeInTheDocument()
    expect(screen.getByRole('checkbox', { name: SWITCH })).not.toBeChecked()
  })
})
