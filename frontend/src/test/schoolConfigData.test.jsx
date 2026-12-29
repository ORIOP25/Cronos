import { fireEvent, screen, waitFor } from '@testing-library/react'
import { QueryClient } from '@tanstack/react-query'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { resetClerkState, setClerkState } from './setup'
import { renderWithProviders } from './testUtils'
import { ApiClientProvider } from '../ApiClientContext'
import {
  useAvailabilityHeatmap,
  useCalendarEvents,
  useClassHourSettings,
  useCreateCalendarEvent,
  useGridChangePending,
  useGridConfiguration,
  useGridSettings,
  usePublicTimetable,
  useSchedulePriorities,
  useSchoolSettings,
  useSoftResetSchoolYear,
} from '../features/schoolConfig/data'

vi.mock('../apiClient', () => ({
  default: {
    get: vi.fn(),
    post: vi.fn(),
  },
}))

import apiClient from '../apiClient'

let activeOrgId

function SchoolConfigDataProbe() {
  const settings = useSchoolSettings()
  const calendar = useCalendarEvents()
  const heatmap = useAvailabilityHeatmap()

  return (
    <output>
      {settings.data?.organization}
      {calendar.data?.[0]?.organization}
      {heatmap.data?.[0]?.organization}
    </output>
  )
}

function SchoolConfigOptionsProbe() {
  useCalendarEvents()
  useSchoolSettings()
  useSchedulePriorities()
  useClassHourSettings()
  usePublicTimetable()
  useGridSettings()
  useGridConfiguration()
  useGridChangePending()
  useAvailabilityHeatmap()
  return null
}

function SoftResetProbe() {
  const softReset = useSoftResetSchoolYear()
  return <button onClick={() => softReset.mutate({ confirm_phrase: 'Confirmo' })}>Reset</button>
}

function CreateEventProbe() {
  const createEvent = useCreateCalendarEvent()
  return (
    <button onClick={() => createEvent.mutate({ name: 'Estágio', event_type: 'internship_flow' })}>
      Criar fluxo
    </button>
  )
}

describe('school configuration data hooks', () => {
  beforeEach(() => {
    resetClerkState()
    vi.clearAllMocks()
    activeOrgId = 'org-a'
    setClerkState({ orgId: activeOrgId })
    apiClient.get.mockImplementation(() => Promise.resolve([
      { organization: activeOrgId },
    ]))
    apiClient.post.mockResolvedValue({ message: 'ok' })
  })

  it('changes settings, calendar, and heatmap data when the active organization changes', async () => {
    apiClient.get.mockImplementation((url) => Promise.resolve(
      url === '/school/settings/'
        ? { organization: activeOrgId }
        : [{ organization: activeOrgId }],
    ))

    const view = renderWithProviders(<SchoolConfigDataProbe />)

    expect(await screen.findByText('org-aorg-aorg-a')).toBeInTheDocument()

    activeOrgId = 'org-b'
    setClerkState({ orgId: activeOrgId })
    view.rerender(<SchoolConfigDataProbe />)

    expect(await screen.findByText('org-borg-borg-b')).toBeInTheDocument()
    expect(screen.queryByText('org-aorg-aorg-a')).not.toBeInTheDocument()
    expect(apiClient.get.mock.calls.map(([url]) => url)).toEqual([
      '/school/settings/',
      '/school/calendar-events/',
      '/analytics/availability-heatmap',
      '/school/settings/',
      '/school/calendar-events/',
      '/analytics/availability-heatmap',
    ])
  })

  it('keeps semi-static school configuration reads fresh for five minutes without refetching on focus', async () => {
    const { queryClient } = renderWithProviders(<SchoolConfigOptionsProbe />)

    await waitFor(() => expect(apiClient.get).toHaveBeenCalledTimes(9))
    const queries = queryClient.getQueryCache().getAll()
    expect(queries).toHaveLength(9)
    for (const query of queries) {
      expect(query.options.staleTime, String(query.queryKey)).toBe(300_000)
      expect(query.options.refetchOnWindowFocus, String(query.queryKey)).toBe(false)
    }
  })

  it('reads school configuration through the API client of the active context', async () => {
    const contextClient = { get: vi.fn().mockResolvedValue([{ organization: 'context-org' }]) }
    function ContextProbe() {
      const calendar = useCalendarEvents()
      return <output>{calendar.data?.[0]?.organization}</output>
    }

    renderWithProviders(
      <ApiClientProvider client={contextClient}>
        <ContextProbe />
      </ApiClientProvider>,
    )

    expect(await screen.findByText('context-org')).toBeInTheDocument()
    expect(contextClient.get).toHaveBeenCalledWith('/school/calendar-events/')
    expect(apiClient.get).not.toHaveBeenCalled()
  })

  it('does not request organization data until an organization is active', async () => {
    setClerkState({ orgId: null })

    renderWithProviders(<SchoolConfigDataProbe />)

    await waitFor(() => expect(apiClient.get).not.toHaveBeenCalled())
  })

  it('invalidates the schedule, occurrences and draft caches after saving a flow', async () => {
    const { queryClient } = renderWithProviders(<CreateEventProbe />)
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')

    fireEvent.click(screen.getByRole('button', { name: 'Criar fluxo' }))

    await waitFor(() => expect(apiClient.post).toHaveBeenCalledWith(
      '/school/calendar-events/',
      expect.objectContaining({ event_type: 'internship_flow' }),
    ))
    await waitFor(() => {
      expect(invalidate.mock.calls.map(([options]) => options.queryKey)).toEqual(
        expect.arrayContaining([
          ['weekSchedule', activeOrgId],
          ['occurrences', activeOrgId],
          ['scheduler-status', activeOrgId],
          ['scheduler-current-draft', activeOrgId],
        ]),
      )
    })
  })

  it('invalidates the weekly teacher roles only for the current organization after saving a calendar event', async () => {
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity } },
    })
    renderWithProviders(<CreateEventProbe />, { queryClient })
    const current = ['teacher-role-week', activeOrgId, 7, '2026-01-05']
    const other = ['teacher-role-week', 'org-b', 7, '2026-01-05']
    queryClient.setQueryData(current, { entries: [] })
    queryClient.setQueryData(other, { entries: [] })

    fireEvent.click(screen.getByRole('button', { name: 'Criar fluxo' }))

    await waitFor(() => expect(apiClient.post).toHaveBeenCalledWith(
      '/school/calendar-events/',
      expect.objectContaining({ event_type: 'internship_flow' }),
    ))
    await waitFor(() => expect(queryClient.getQueryState(current).isInvalidated).toBe(true))
    expect(queryClient.getQueryState(other).isInvalidated).toBe(false)
  })

  it('resets only queries belonging to the active organization after a soft reset', async () => {
    const { queryClient } = renderWithProviders(<SoftResetProbe />)
    const invalidateQueries = vi.spyOn(queryClient, 'invalidateQueries')

    fireEvent.click(screen.getByRole('button', { name: 'Reset' }))

    await waitFor(() => expect(apiClient.post).toHaveBeenCalledWith(
      '/school/settings/soft-reset',
      { confirm_phrase: 'Confirmo' },
    ))
    await waitFor(() => expect(invalidateQueries.mock.calls.some(([options]) => typeof options?.predicate === 'function')).toBe(true))

    const { predicate } = invalidateQueries.mock.calls.find(([options]) => typeof options?.predicate === 'function')[0]
    expect(predicate({ queryKey: ['org-settings', 'org-a'] })).toBe(false)
    expect(predicate({ queryKey: ['scheduler-status', 'org-a'] })).toBe(true)
    expect(predicate({ queryKey: ['calendar-events', 'org-b'] })).toBe(false)
    expect(predicate({ queryKey: ['unscoped'] })).toBe(false)
  })
})
