// @vitest-environment node
import { QueryClient } from '@tanstack/react-query'
import { describe, expect, it, vi } from 'vitest'
import {
  EPHEMERAL_GC_TIME,
  HEAVY_GC_TIME,
  invalidateOrgQueries,
  orgQueryKey,
  removeOrgQueries,
} from '../features/queryKeys'

describe('organization query helpers', () => {
  it('builds resource, organization, and scope keys in that order', () => {
    expect(orgQueryKey('calendar-events', 'org_a', '2026')).toEqual([
      'calendar-events',
      'org_a',
      '2026',
    ])
  })

  it('defines the lifecycle budgets for temporary and heavy results', () => {
    expect(EPHEMERAL_GC_TIME).toBe(60_000)
    expect(HEAVY_GC_TIME).toBe(120_000)
  })

  it('invalidates only requested roots for the selected organization', async () => {
    const queryClient = new QueryClient()
    const keys = {
      settingsA: orgQueryKey('org-settings', 'org_a'),
      calendarA: orgQueryKey('calendar-events', 'org_a', '2026'),
      heatmapA: orgQueryKey('heatmap', 'org_a'),
      settingsB: orgQueryKey('org-settings', 'org_b'),
    }
    Object.values(keys).forEach((key) => queryClient.setQueryData(key, {}))

    await invalidateOrgQueries(queryClient, 'org_a', ['org-settings', 'calendar-events'])

    expect(queryClient.getQueryState(keys.settingsA).isInvalidated).toBe(true)
    expect(queryClient.getQueryState(keys.calendarA).isInvalidated).toBe(true)
    expect(queryClient.getQueryState(keys.heatmapA).isInvalidated).toBe(false)
    expect(queryClient.getQueryState(keys.settingsB).isInvalidated).toBe(false)
  })

  it('removes every query of the previous organization and keeps shared and current ones', () => {
    const queryClient = new QueryClient()
    const keys = {
      oldList: orgQueryKey('classes', 'org_a'),
      oldScoped: orgQueryKey('class-subjects', 'org_a', 11),
      newList: orgQueryKey('classes', 'org_b'),
      newScoped: orgQueryKey('class-subjects', 'org_b', 11),
      publicTimetable: ['public-timetable', 'org_a'],
      publicWeek: ['public-timetable', 'token', 'week', 3, '2026-09-21'],
      publicFreeRooms: ['public-free-rooms', 'org_a', '2026-09-21'],
      unscoped: ['legal-status', 'user_1'],
    }
    Object.values(keys).forEach((key) => queryClient.setQueryData(key, {}))

    removeOrgQueries(queryClient, 'org_a')

    expect(queryClient.getQueryData(keys.oldList)).toBeUndefined()
    expect(queryClient.getQueryData(keys.oldScoped)).toBeUndefined()
    expect(queryClient.getQueryData(keys.newList)).toEqual({})
    expect(queryClient.getQueryData(keys.newScoped)).toEqual({})
    expect(queryClient.getQueryData(keys.publicTimetable)).toEqual({})
    expect(queryClient.getQueryData(keys.publicWeek)).toEqual({})
    expect(queryClient.getQueryData(keys.publicFreeRooms)).toEqual({})
    expect(queryClient.getQueryData(keys.unscoped)).toEqual({})
  })

  it('ignores a missing organization', () => {
    const queryClient = new QueryClient()
    const key = orgQueryKey('classes', 'org_a')
    queryClient.setQueryData(key, {})
    const remove = vi.spyOn(queryClient, 'removeQueries')

    removeOrgQueries(queryClient, null)
    removeOrgQueries(queryClient, undefined)
    removeOrgQueries(queryClient, '')

    expect(remove).not.toHaveBeenCalled()
    expect(queryClient.getQueryData(key)).toEqual({})
  })
})
