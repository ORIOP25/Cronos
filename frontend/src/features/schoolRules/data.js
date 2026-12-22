import { useOrganization } from '@clerk/react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useApiClient } from '../../ApiClientContext'
import { invalidateOrgQueries, orgQueryKey } from '../queryKeys'
import { invalidatePreparationQueries } from '../readiness/data'

const RULES = 'school-rules'
const RULE_DEPENDENCIES = [RULES, 'scheduler-status', 'scheduler-current-draft']

function useOrganizationId() {
  return useOrganization().organization?.id
}

function useRuleWrite(mutationFn) {
  const queryClient = useQueryClient()
  const orgId = useOrganizationId()
  return useMutation({
    mutationFn,
    onSuccess: () => {
      void invalidateOrgQueries(queryClient, orgId, RULE_DEPENDENCIES)
      void invalidatePreparationQueries(queryClient, orgId)
    },
  })
}

export function useSchoolRules() {
  const apiClient = useApiClient()
  const orgId = useOrganizationId()
  return useQuery({
    queryKey: orgQueryKey(RULES, orgId),
    queryFn: () => apiClient.get('/school-rules'),
    enabled: Boolean(orgId),
  })
}

export function useSaveRule() {
  const apiClient = useApiClient()
  return useRuleWrite(({ id, body }) => (
    id ? apiClient.put(`/school-rules/${id}`, body) : apiClient.post('/school-rules', body)
  ))
}

export function useSetRuleStatus() {
  const apiClient = useApiClient()
  return useRuleWrite(({ id, status }) => apiClient.patch(`/school-rules/${id}/status`, { status }))
}

export function useDeleteRule() {
  const apiClient = useApiClient()
  return useRuleWrite((id) => apiClient.delete(`/school-rules/${id}`))
}

/**
 * The effect of a rule before saving it. The body is the query key, so a late
 * answer for an older body can never replace the answer for the current one.
 */
export function useRulePreview(body) {
  const apiClient = useApiClient()
  const orgId = useOrganizationId()
  return useQuery({
    queryKey: orgQueryKey('school-rules-preview', orgId, body),
    queryFn: () => apiClient.post('/school-rules/preview', body),
    enabled: Boolean(orgId) && Boolean(body),
    retry: false,
    gcTime: 0,
  })
}
