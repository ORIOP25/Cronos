import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import SchoolConfig from '../pages/SchoolConfig'
import { renderWithProviders } from './testUtils'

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

const ENDPOINT = '/school/settings/public-timetable'
const FIRST_TOKEN = 'firstTokenAAAAAAAAAAAA'
const SECOND_TOKEN = 'secondTokenBBBBBBBBBBB'

function linkFor(token) {
  return `${globalThis.location.origin}/horario/${token}`
}

function openTab() {
  renderWithProviders(<SchoolConfig />)
  fireEvent.click(screen.getByRole('tab', { name: 'Horário público' }))
}

describe('SchoolConfig public timetable', () => {
  let state

  beforeEach(() => {
    vi.clearAllMocks()
    state = { enabled: false, token: null }
    apiClient.get.mockImplementation((url) => {
      if (url === ENDPOINT) return Promise.resolve(state)
      if (url === '/school/settings/') return Promise.resolve({})
      return Promise.resolve([])
    })
    apiClient.put.mockImplementation((url, payload) => {
      state = { enabled: payload.enabled, token: state.token ?? FIRST_TOKEN }
      return Promise.resolve(state)
    })
    apiClient.post.mockImplementation((url) => {
      if (url === `${ENDPOINT}/regenerate`) {
        state = { ...state, token: SECOND_TOKEN }
        return Promise.resolve(state)
      }
      return Promise.resolve({})
    })
  })

  it('starts off and shows the link with a copy button once turned on', async () => {
    openTab()

    const toggle = await screen.findByRole('checkbox', {
      name: 'Mostrar o horário das turmas num link público',
    })
    expect(toggle).not.toBeChecked()
    expect(screen.queryByRole('button', { name: 'Copiar link' })).not.toBeInTheDocument()

    fireEvent.click(toggle)

    await waitFor(() => expect(apiClient.put).toHaveBeenCalledWith(ENDPOINT, { enabled: true }))
    expect(await screen.findByText(linkFor(FIRST_TOKEN))).toBeInTheDocument()
    expect(screen.getByRole('checkbox', { name: 'Mostrar o horário das turmas num link público' })).toBeChecked()
    expect(screen.getByRole('button', { name: 'Copiar link' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Gerar novo link' })).toBeInTheDocument()
  })

  it('keeps the link when the new-link confirmation is cancelled', async () => {
    state = { enabled: true, token: FIRST_TOKEN }
    openTab()
    await screen.findByText(linkFor(FIRST_TOKEN))

    fireEvent.click(screen.getByRole('button', { name: 'Gerar novo link' }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText(/O link atual deixa de funcionar/)).toBeInTheDocument()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancelar' }))

    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(apiClient.post).not.toHaveBeenCalledWith(`${ENDPOINT}/regenerate`)
    expect(screen.getByText(linkFor(FIRST_TOKEN))).toBeInTheDocument()
  })

  it('shows the new link after the confirmation', async () => {
    state = { enabled: true, token: FIRST_TOKEN }
    openTab()
    await screen.findByText(linkFor(FIRST_TOKEN))

    fireEvent.click(screen.getByRole('button', { name: 'Gerar novo link' }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Gerar novo link' }))

    expect(await screen.findByText(linkFor(SECOND_TOKEN))).toBeInTheDocument()
    expect(apiClient.post).toHaveBeenCalledWith(`${ENDPOINT}/regenerate`)
    expect(screen.queryByText(linkFor(FIRST_TOKEN))).not.toBeInTheDocument()
  })
})
