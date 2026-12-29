import { QueryClient } from '@tanstack/react-query'
import { waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { renderWithProviders } from './testUtils'
import { resetClerkState, setClerkState } from './setup'
import App from '../App'

function createCachedQueryClient() {
  return new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: Infinity } },
  })
}

function renderApp(queryClient) {
  window.history.replaceState({}, '', '/pagina-inexistente')
  return renderWithProviders(<App />, { queryClient })
}

describe('App organization cache lifecycle', () => {
  beforeEach(() => {
    resetClerkState()
    vi.clearAllMocks()
  })

  afterEach(() => {
    resetClerkState()
    vi.clearAllMocks()
  })

  it('removes the previous organization queries when the organization changes', async () => {
    setClerkState({ isSignedIn: true, isLoaded: true, orgId: 'org-a' })
    const queryClient = createCachedQueryClient()
    const keys = {
      oldList: ['classes', 'org-a'],
      oldScoped: ['class-subjects', 'org-a', 11],
      newList: ['classes', 'org-b'],
      newScoped: ['class-subjects', 'org-b', 11],
      publicTimetable: ['public-timetable', 'org-a'],
      publicFreeRooms: ['public-free-rooms', 'org-a', '2026-09-21'],
      unscoped: ['legal-status', 'user_1'],
    }
    Object.values(keys).forEach((key) => queryClient.setQueryData(key, { cached: true }))

    const { rerender } = renderApp(queryClient)
    expect(queryClient.getQueryData(keys.oldList)).toEqual({ cached: true })

    setClerkState({ orgId: 'org-b' })
    rerender(<App />)

    await waitFor(() => expect(queryClient.getQueryData(keys.oldList)).toBeUndefined())
    expect(queryClient.getQueryData(keys.oldScoped)).toBeUndefined()
    expect(queryClient.getQueryData(keys.newList)).toEqual({ cached: true })
    expect(queryClient.getQueryData(keys.newScoped)).toEqual({ cached: true })
    expect(queryClient.getQueryData(keys.publicTimetable)).toEqual({ cached: true })
    expect(queryClient.getQueryData(keys.publicFreeRooms)).toEqual({ cached: true })
    expect(queryClient.getQueryData(keys.unscoped)).toEqual({ cached: true })
  })

  it('keeps cached queries on the first organization activation', async () => {
    setClerkState({ isSignedIn: true, isLoaded: true, orgId: null })
    const queryClient = createCachedQueryClient()
    queryClient.setQueryData(['classes', 'org-a'], { cached: true })

    const { rerender } = renderApp(queryClient)
    setClerkState({ orgId: 'org-a' })
    rerender(<App />)

    await waitFor(() => expect(window.location.pathname).toBe('/pagina-inexistente'))
    expect(queryClient.getQueryData(['classes', 'org-a'])).toEqual({ cached: true })
  })

  it('does not touch the cache for signed-out visitors', async () => {
    setClerkState({ isSignedIn: false, isLoaded: true, orgId: null })
    const queryClient = createCachedQueryClient()
    queryClient.setQueryData(['classes', 'org-a'], { cached: true })
    queryClient.setQueryData(['public-timetable', 'token'], { cached: true })

    renderApp(queryClient)

    await waitFor(() => expect(window.location.pathname).toBe('/pagina-inexistente'))
    expect(queryClient.getQueryData(['classes', 'org-a'])).toEqual({ cached: true })
    expect(queryClient.getQueryData(['public-timetable', 'token'])).toEqual({ cached: true })
  })
})
