import { useOrganization } from '@clerk/react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useApiClient } from '../../ApiClientContext'
import { invalidateOrgQueries, orgQueryKey } from '../queryKeys'
import { invalidatePreparationQueries } from '../readiness/data'

const RESOURCES = {
  roleTypes: 'role-types',
  roleSettings: 'role-settings',
  teacherRoles: 'teacher-roles',
  teacherRoleWeek: 'teacher-role-week',
  meetings: 'meetings',
}

const ROLE_CATALOG_DEPENDENCIES = [
  RESOURCES.roleTypes,
  RESOURCES.roleSettings,
  RESOURCES.teacherRoles,
  RESOURCES.teacherRoleWeek,
  RESOURCES.meetings,
  'weekSchedule',
  'scheduler-status',
  'scheduler-current-draft',
]

const TEACHER_ROLE_DEPENDENCIES = [
  RESOURCES.teacherRoles,
  RESOURCES.teacherRoleWeek,
  RESOURCES.meetings,
  'weekSchedule',
  'scheduler-status',
  'scheduler-current-draft',
]

const MEETING_DEPENDENCIES = [
  RESOURCES.meetings,
  RESOURCES.teacherRoleWeek,
  'weekSchedule',
  'occurrences',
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

function useRoleWrite(mutationFn, dependencies) {
  const queryClient = useQueryClient()
  const orgId = useOrganizationId()
  return useMutation({
    mutationFn,
    onSuccess: () => {
      void invalidateOrgQueries(queryClient, orgId, dependencies)
      void invalidatePreparationQueries(queryClient, orgId)
    },
  })
}

export function useRoleTypes({ enabled = true } = {}) {
  const apiClient = useApiClient()
  const orgId = useOrganizationId()
  return useQuery({
    queryKey: orgQueryKey(RESOURCES.roleTypes, orgId),
    queryFn: () => apiClient.get('/role-types'),
    enabled: Boolean(orgId) && enabled,
    ...SEMI_STATIC_OPTS,
  })
}

export function useCreateRoleType() {
  const apiClient = useApiClient()
  return useRoleWrite((payload) => apiClient.post('/role-types', payload), ROLE_CATALOG_DEPENDENCIES)
}

export function useUpdateRoleType() {
  const apiClient = useApiClient()
  return useRoleWrite(
    ({ id, ...payload }) => apiClient.patch(`/role-types/${id}`, payload),
    ROLE_CATALOG_DEPENDENCIES,
  )
}

export function useDeleteRoleType() {
  const apiClient = useApiClient()
  return useRoleWrite((id) => apiClient.delete(`/role-types/${id}`), ROLE_CATALOG_DEPENDENCIES)
}

export function useRoleSettings({ enabled = true } = {}) {
  const apiClient = useApiClient()
  const orgId = useOrganizationId()
  return useQuery({
    queryKey: orgQueryKey(RESOURCES.roleSettings, orgId),
    queryFn: () => apiClient.get('/role-settings'),
    enabled: Boolean(orgId) && enabled,
    ...SEMI_STATIC_OPTS,
  })
}

export function useUpdateRoleSettings() {
  const apiClient = useApiClient()
  const queryClient = useQueryClient()
  const orgId = useOrganizationId()
  return useMutation({
    mutationFn: (payload) => apiClient.put('/role-settings', payload),
    onSuccess: (data) => {
      queryClient.setQueryData(orgQueryKey(RESOURCES.roleSettings, orgId), data)
      void invalidateOrgQueries(queryClient, orgId, ROLE_CATALOG_DEPENDENCIES)
      void invalidatePreparationQueries(queryClient, orgId)
    },
  })
}

export function useTeacherRoles(teacherId, { enabled = true } = {}) {
  const apiClient = useApiClient()
  const orgId = useOrganizationId()
  return useQuery({
    queryKey: orgQueryKey(RESOURCES.teacherRoles, orgId, teacherId),
    queryFn: () => apiClient.get(`/teachers/${teacherId}/roles`),
    enabled: Boolean(orgId) && Boolean(teacherId) && enabled,
    ...SEMI_STATIC_OPTS,
  })
}

export function useCreateTeacherRole() {
  const apiClient = useApiClient()
  return useRoleWrite(
    ({ teacherId, payload }) => apiClient.post(`/teachers/${teacherId}/roles`, payload),
    TEACHER_ROLE_DEPENDENCIES,
  )
}

export function useUpdateTeacherRole() {
  const apiClient = useApiClient()
  return useRoleWrite(
    ({ teacherId, roleId, payload }) => apiClient.patch(`/teachers/${teacherId}/roles/${roleId}`, payload),
    TEACHER_ROLE_DEPENDENCIES,
  )
}

export function useDeleteTeacherRole() {
  const apiClient = useApiClient()
  return useRoleWrite(
    ({ teacherId, roleId }) => apiClient.delete(`/teachers/${teacherId}/roles/${roleId}`),
    TEACHER_ROLE_DEPENDENCIES,
  )
}

export function useTeacherRoleWeek(teacherId, weekStart, { enabled = true } = {}) {
  const apiClient = useApiClient()
  const orgId = useOrganizationId()
  return useQuery({
    queryKey: orgQueryKey(RESOURCES.teacherRoleWeek, orgId, teacherId, weekStart),
    queryFn: () => apiClient.get(`/teachers/${teacherId}/roles/week`, {
      params: { week_start: weekStart },
    }),
    enabled: Boolean(orgId) && Boolean(teacherId) && Boolean(weekStart) && enabled,
    ...SEMI_STATIC_OPTS,
  })
}

export function useMeetings({ enabled = true } = {}) {
  const apiClient = useApiClient()
  const orgId = useOrganizationId()
  return useQuery({
    queryKey: orgQueryKey(RESOURCES.meetings, orgId),
    queryFn: () => apiClient.get('/meetings'),
    enabled: Boolean(orgId) && enabled,
    ...SEMI_STATIC_OPTS,
  })
}

export function usePreviewMeetingChange() {
  const apiClient = useApiClient()
  return useMutation({
    mutationFn: (payload) => apiClient.post('/meetings/preview', payload),
  })
}

export function useCreateMeeting() {
  const apiClient = useApiClient()
  return useRoleWrite((payload) => apiClient.post('/meetings', payload), MEETING_DEPENDENCIES)
}

export function useUpdateMeeting() {
  const apiClient = useApiClient()
  return useRoleWrite(
    ({ id, ...payload }) => apiClient.patch(`/meetings/${id}`, payload),
    MEETING_DEPENDENCIES,
  )
}

export function useDeleteMeeting() {
  const apiClient = useApiClient()
  return useRoleWrite((id) => apiClient.delete(`/meetings/${id}`), MEETING_DEPENDENCIES)
}
