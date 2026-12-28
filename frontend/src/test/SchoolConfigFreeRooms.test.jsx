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

const ENDPOINT = '/school/settings/free-rooms'
const FIRST_TOKEN = 'firstRoomsTokenAAAAAA'
const SECOND_TOKEN = 'secondRoomsTokenBBBBB'
const DESCRIPTION = 'Uma página sem conta mostra as salas livres de cada dia. Não mostra turmas, professores nem disciplinas.'
const SWITCH_LABEL = 'Mostrar as salas livres num link público'

function linkFor(token) {
  return `${globalThis.location.origin}/salas-livres/${token}`
}

function openTab() {
  renderWithRouter(<SchoolConfig />)
  fireEvent.click(screen.getByRole('tab', { name: 'Salas livres' }))
}

describe('SchoolConfig free rooms', () => {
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
      if (url !== ENDPOINT) return Promise.resolve({})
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

  it('shows the free rooms description and starts off', async () => {
    openTab()

    const toggle = await screen.findByRole('checkbox', { name: SWITCH_LABEL })
    expect(toggle).not.toBeChecked()
    expect(screen.getByText(DESCRIPTION)).toBeInTheDocument()
    expect(screen.getByRole('heading', { level: 2, name: 'Salas livres' })).toBeInTheDocument()
    expect(screen.getAllByRole('heading', { name: 'Salas livres' })).toHaveLength(1)
    expect(
      screen.getByRole('heading', { level: 2, name: 'Link das salas livres' }),
    ).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Copiar link' })).not.toBeInTheDocument()
  })

  it('shows the free rooms link with a copy button once turned on', async () => {
    openTab()

    const toggle = await screen.findByRole('checkbox', { name: SWITCH_LABEL })
    fireEvent.click(toggle)

    await waitFor(() => expect(apiClient.put).toHaveBeenCalledWith(ENDPOINT, { enabled: true }))
    expect(await screen.findByText(linkFor(FIRST_TOKEN))).toBeInTheDocument()
    expect(screen.getByRole('checkbox', { name: SWITCH_LABEL })).toBeChecked()
    expect(screen.getByRole('button', { name: 'Copiar link' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Gerar novo link' })).toBeInTheDocument()
  })

  it('keeps the free rooms link when the new-link confirmation is cancelled', async () => {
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

  it('shows the new free rooms link after the confirmation', async () => {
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
