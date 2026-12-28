import { useOrganization } from '@clerk/react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import apiClient from '../../apiClient'
import { HEAVY_GC_TIME, invalidateOrgQueries, orgQueryKey } from '../queryKeys'
import { invalidatePreparationQueries } from '../readiness/data'

const RESOURCES = {
  calendar: 'calendar-events',
  classHours: 'class-hour-settings',
  gridChangesPending: 'grid-change-pending',
  gridConfiguration: 'grid-configuration',
  gridSettings: 'org-grid-settings',
  heatmap: 'heatmap',
  settings: 'org-settings',
  schedulePriorities: 'schedule-priorities',
  publicTimetable: 'public-timetable',
  freeRooms: 'free-rooms',
}

const CALENDAR_DEPENDENCIES = [
  RESOURCES.calendar,
  'weekSchedule',
  'scheduler-status',
  'scheduler-current-draft',
  'occurrences',
  'teacher-role-week',
]

const GRID_DEPENDENCIES = [
  RESOURCES.gridSettings,
  RESOURCES.gridConfiguration,
  RESOURCES.gridChangesPending,
  'timeslots',
  'my-availability',
  RESOURCES.heatmap,
  'weekSchedule',
  'dashboard',
  'scheduler-status',
  'scheduler-current-draft',
]

const SEMI_STATIC_OPTS = {
  staleTime: 1000 * 60 * 5,
  refetchOnWindowFocus: false,
}

function useOrganizationId() {
  return useOrganization().organization?.id
}

export function useCalendarEvents() {
  const orgId = useOrganizationId()
  return useQuery({
    queryKey: orgQueryKey(RESOURCES.calendar, orgId),
    enabled: Boolean(orgId),
    queryFn: () => apiClient.get('/school/calendar-events/'),
    ...SEMI_STATIC_OPTS,
  })
}

export function useCreateCalendarEvent() {
  const orgId = useOrganizationId()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (payload) => apiClient.post('/school/calendar-events/', payload),
    onSuccess: () => {
      void invalidateOrgQueries(queryClient, orgId, CALENDAR_DEPENDENCIES)
      void invalidatePreparationQueries(queryClient, orgId)
    },
  })
}

export function usePreviewCalendarEventChange() {
  return useMutation({
    mutationFn: (payload) => apiClient.post('/school/calendar-events/preview', payload),
  })
}

export function useUpdateCalendarEvent() {
  const orgId = useOrganizationId()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ id, ...payload }) => apiClient.put(`/school/calendar-events/${id}`, payload),
    onSuccess: () => {
      void invalidateOrgQueries(queryClient, orgId, CALENDAR_DEPENDENCIES)
      void invalidatePreparationQueries(queryClient, orgId)
    },
  })
}

export function useDeleteCalendarEvent() {
  const orgId = useOrganizationId()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (id) => apiClient.delete(`/school/calendar-events/${id}`),
    onSuccess: () => {
      void invalidateOrgQueries(queryClient, orgId, CALENDAR_DEPENDENCIES)
      void invalidatePreparationQueries(queryClient, orgId)
    },
  })
}

export function useSchoolSettings() {
  const orgId = useOrganizationId()
  return useQuery({
    queryKey: orgQueryKey(RESOURCES.settings, orgId),
    enabled: Boolean(orgId),
    queryFn: () => apiClient.get('/school/settings/'),
    ...SEMI_STATIC_OPTS,
  })
}

export function useSchedulePriorities() {
  const orgId = useOrganizationId()
  return useQuery({
    queryKey: orgQueryKey(RESOURCES.schedulePriorities, orgId),
    enabled: Boolean(orgId),
    queryFn: () => apiClient.get('/school/settings/schedule-priorities'),
    ...SEMI_STATIC_OPTS,
  })
}

export function useUpdateSchedulePriorities() {
  const orgId = useOrganizationId()
  const queryClient = useQueryClient()
  return useMutation({
    mutationKey: orgQueryKey(RESOURCES.schedulePriorities, orgId),
    mutationFn: (payload) => apiClient.put('/school/settings/schedule-priorities', payload),
    onSuccess: (data) => {
      queryClient.setQueryData(orgQueryKey(RESOURCES.schedulePriorities, orgId), data)
      void invalidateOrgQueries(queryClient, orgId, ['scheduler-status', 'scheduler-current-draft'])
    },
  })
}

export function useClassHourSettings() {
  const orgId = useOrganizationId()
  return useQuery({
    queryKey: orgQueryKey(RESOURCES.classHours, orgId),
    enabled: Boolean(orgId),
    queryFn: () => apiClient.get('/school/settings/class-hours'),
    ...SEMI_STATIC_OPTS,
  })
}

export function useUpdateClassHourSettings() {
  const orgId = useOrganizationId()
  const queryClient = useQueryClient()
  return useMutation({
    mutationKey: orgQueryKey(RESOURCES.classHours, orgId),
    mutationFn: (payload) => apiClient.put('/school/settings/class-hours', payload),
    onSuccess: (data) => {
      queryClient.setQueryData(orgQueryKey(RESOURCES.classHours, orgId), data)
      void invalidateOrgQueries(queryClient, orgId, ['scheduler-status', 'scheduler-current-draft', 'progression'])
    },
  })
}

function usePublicLinkSettings(resource, path) {
  const orgId = useOrganizationId()
  return useQuery({
    queryKey: orgQueryKey(resource, orgId),
    enabled: Boolean(orgId),
    queryFn: () => apiClient.get(path),
    ...SEMI_STATIC_OPTS,
  })
}

function usePublicLinkMutation(resource, mutationFn) {
  const orgId = useOrganizationId()
  const queryClient = useQueryClient()
  return useMutation({
    mutationKey: orgQueryKey(resource, orgId),
    mutationFn,
    onSuccess: (data) => queryClient.setQueryData(orgQueryKey(resource, orgId), data),
  })
}

export function usePublicTimetable() {
  return usePublicLinkSettings(RESOURCES.publicTimetable, '/school/settings/public-timetable')
}

export function useSetPublicTimetableEnabled() {
  return usePublicLinkMutation(RESOURCES.publicTimetable, (enabled) => apiClient.put('/school/settings/public-timetable', { enabled }))
}

export function useRegeneratePublicTimetable() {
  return usePublicLinkMutation(RESOURCES.publicTimetable, () => apiClient.post('/school/settings/public-timetable/regenerate'))
}

export function useFreeRooms() {
  return usePublicLinkSettings(RESOURCES.freeRooms, '/school/settings/free-rooms')
}

export function useSetFreeRoomsEnabled() {
  return usePublicLinkMutation(RESOURCES.freeRooms, (enabled) => apiClient.put('/school/settings/free-rooms', { enabled }))
}

export function useRegenerateFreeRooms() {
  return usePublicLinkMutation(RESOURCES.freeRooms, () => apiClient.post('/school/settings/free-rooms/regenerate'))
}

// The switches are read from the current member, which teachers and the menu also use.
export function useSaveLessonSwitches() {
  const orgId = useOrganizationId()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (payload) => apiClient.post('/school/settings/', payload),
    onSuccess: (data) => {
      queryClient.setQueryData(orgQueryKey(RESOURCES.settings, orgId), data)
      queryClient.setQueryData(orgQueryKey('current-member', orgId), (member) => member && {
        ...member,
        lesson_logs_enabled: data.lesson_logs_enabled,
        lesson_approval_enabled: data.lesson_approval_enabled,
      })
      void invalidateOrgQueries(queryClient, orgId, ['current-member', 'dashboard'])
    },
  })
}

export function useSoftResetSchoolYear() {
  const orgId = useOrganizationId()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (payload) => apiClient.post('/school/settings/soft-reset', payload),
    onSuccess: () => {
      void queryClient.invalidateQueries({
        predicate: (query) => query.queryKey[1] === orgId && query.queryKey[0] !== RESOURCES.settings,
      })
      void invalidatePreparationQueries(queryClient, orgId)
    },
  })
}

export function useUpsertSchoolSettings() {
  const orgId = useOrganizationId()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (payload) => apiClient.post('/school/settings/', payload),
    onSuccess: (data) => {
      queryClient.setQueryData(orgQueryKey(RESOURCES.settings, orgId), data)
      void invalidateOrgQueries(queryClient, orgId, [RESOURCES.settings, RESOURCES.calendar])
      void invalidatePreparationQueries(queryClient, orgId)
    },
  })
}

const buildingScope = (buildingId) => (buildingId ? ['building', buildingId] : [])

const postForBuilding = (url, payload, buildingId) => (
  buildingId
    ? apiClient.post(url, payload, { params: { building_id: buildingId } })
    : apiClient.post(url, payload)
)

export function useGridSettings(buildingId) {
  const orgId = useOrganizationId()
  return useQuery({
    queryKey: orgQueryKey(RESOURCES.gridSettings, orgId, ...buildingScope(buildingId)),
    enabled: Boolean(orgId),
    queryFn: async () => {
      try {
        if (!buildingId) return await apiClient.get('/school/grid-settings/')
        return await apiClient.get('/school/grid-settings/', { params: { building_id: buildingId } })
      } catch (error) {
        if (error.response?.status === 404) return null
        throw error
      }
    },
    ...SEMI_STATIC_OPTS,
  })
}

export function useGridConfiguration(buildingId) {
  const orgId = useOrganizationId()
  return useQuery({
    queryKey: orgQueryKey(RESOURCES.gridConfiguration, orgId, ...buildingScope(buildingId)),
    enabled: Boolean(orgId),
    queryFn: () => (
      buildingId
        ? apiClient.get('/school/grid-configuration/', { params: { building_id: buildingId } })
        : apiClient.get('/school/grid-configuration/')
    ),
    ...SEMI_STATIC_OPTS,
  })
}

export function useGridChangePending(buildingId) {
  const orgId = useOrganizationId()
  return useQuery({
    queryKey: orgQueryKey(RESOURCES.gridChangesPending, orgId, ...buildingScope(buildingId)),
    enabled: Boolean(orgId),
    queryFn: () => (
      buildingId
        ? apiClient.get('/school/grid-changes/pending', { params: { building_id: buildingId } })
        : apiClient.get('/school/grid-changes/pending')
    ),
    ...SEMI_STATIC_OPTS,
  })
}

export function useSaveGridSettings() {
  const orgId = useOrganizationId()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (payload) => apiClient.post('/school/grid-settings/', payload),
    onSuccess: (data) => {
      queryClient.setQueryData(orgQueryKey(RESOURCES.gridSettings, orgId), data)
      void invalidateOrgQueries(queryClient, orgId, GRID_DEPENDENCIES)
      void invalidatePreparationQueries(queryClient, orgId)
    },
  })
}

export function useGridChangePreview() {
  return useMutation({
    mutationFn: ({ buildingId, ...payload }) => postForBuilding('/school/grid-changes/preview', payload, buildingId),
  })
}

export function useGridChangePropose() {
  const orgId = useOrganizationId()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ buildingId, ...payload }) => postForBuilding('/school/grid-changes', payload, buildingId),
    onSuccess: () => {
      void invalidateOrgQueries(queryClient, orgId, GRID_DEPENDENCIES)
      void invalidatePreparationQueries(queryClient, orgId)
    },
  })
}

export function useRegenerateGrid() {
  const orgId = useOrganizationId()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ buildingId, ...payload }) => postForBuilding('/school/grid-settings/regenerate', payload, buildingId),
    onSuccess: () => {
      void invalidateOrgQueries(queryClient, orgId, GRID_DEPENDENCIES)
      void invalidatePreparationQueries(queryClient, orgId)
    },
  })
}

export function useAvailabilityHeatmap() {
  const orgId = useOrganizationId()
  return useQuery({
    queryKey: orgQueryKey(RESOURCES.heatmap, orgId),
    enabled: Boolean(orgId),
    queryFn: () => apiClient.get('/analytics/availability-heatmap'),
    ...SEMI_STATIC_OPTS,
    gcTime: HEAVY_GC_TIME,
  })
}
