import { useOrganization } from '@clerk/react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useApiClient } from '../../ApiClientContext'
import { invalidateOrgQueries, orgQueryKey } from '../queryKeys'
import { invalidatePreparationQueries } from '../readiness/data'

const GROUPS = 'student-groups'
const GROUP_DEPENDENCIES = [GROUPS, 'scheduler-status', 'scheduler-current-draft']

function useGroupWrite(mutationFn) {
  const queryClient = useQueryClient()
  const orgId = useOrganization().organization?.id
  return useMutation({
    mutationFn,
    onSuccess: () => {
      void invalidateOrgQueries(queryClient, orgId, GROUP_DEPENDENCIES)
      void invalidatePreparationQueries(queryClient, orgId)
    },
  })
}

export function useStudentGroups() {
  const apiClient = useApiClient()
  const orgId = useOrganization().organization?.id
  return useQuery({
    queryKey: orgQueryKey(GROUPS, orgId),
    queryFn: () => apiClient.get('/student-groups'),
    enabled: Boolean(orgId),
  })
}

export function useSaveGroup() {
  const apiClient = useApiClient()
  return useGroupWrite(({ id, body }) => (
    id ? apiClient.put(`/student-groups/${id}`, body) : apiClient.post('/student-groups', body)
  ))
}

export function useDeleteGroup() {
  const apiClient = useApiClient()
  return useGroupWrite((id) => apiClient.delete(`/student-groups/${id}`))
}
