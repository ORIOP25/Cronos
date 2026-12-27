import { useOrganization } from '@clerk/react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import apiClient from '../../apiClient'
import { orgQueryKey } from '../queryKeys'
import { invalidatePreparationQueries } from '../readiness/data'

const FOUNDATION_STATUS_ROOT = 'foundation-status'
const FOUNDATION_DRAFT_ROOT = 'foundation-draft'
export const FOUNDATION_COMPLETE_ROOT = 'foundation-complete'

export function useFoundationStatus() {
  const orgId = useOrganization().organization?.id
  return useQuery({
    queryKey: orgQueryKey(FOUNDATION_STATUS_ROOT, orgId),
    queryFn: () => apiClient.get('/foundation/status'),
    enabled: Boolean(orgId),
    staleTime: 0,
  })
}

export function useFoundationDraft() {
  const orgId = useOrganization().organization?.id
  return useQuery({
    queryKey: orgQueryKey(FOUNDATION_DRAFT_ROOT, orgId),
    queryFn: () => apiClient.get('/foundation/draft'),
    enabled: Boolean(orgId),
    staleTime: 0,
  })
}

export function useSaveFoundationDraft() {
  const orgId = useOrganization().organization?.id
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (payload) => apiClient.put('/foundation/draft', payload),
    onSuccess: (data) => {
      queryClient.setQueryData(orgQueryKey(FOUNDATION_DRAFT_ROOT, orgId), data)
      const cachedStatus = queryClient.getQueryData(orgQueryKey(FOUNDATION_STATUS_ROOT, orgId))
      if (!cachedStatus?.foundation_status || cachedStatus.foundation_status === 'NOT_STARTED') {
        queryClient.invalidateQueries({ queryKey: orgQueryKey(FOUNDATION_STATUS_ROOT, orgId) })
      }
      queryClient.invalidateQueries({ queryKey: orgQueryKey('org-settings', orgId) })
      queryClient.invalidateQueries({ queryKey: orgQueryKey('calendar-events', orgId) })
    },
  })
}

export function useCompleteFoundation() {
  const orgId = useOrganization().organization?.id
  const queryClient = useQueryClient()
  return useMutation({
    mutationKey: orgQueryKey(FOUNDATION_COMPLETE_ROOT, orgId),
    mutationFn: (payload) => apiClient.post('/foundation/complete', payload),
    onSuccess: () => Promise.all([
      queryClient.invalidateQueries({ queryKey: orgQueryKey(FOUNDATION_STATUS_ROOT, orgId) }),
      queryClient.invalidateQueries({ queryKey: orgQueryKey(FOUNDATION_DRAFT_ROOT, orgId) }),
      queryClient.invalidateQueries({ queryKey: orgQueryKey('org-settings', orgId) }),
      queryClient.invalidateQueries({ queryKey: orgQueryKey('calendar-events', orgId) }),
      queryClient.invalidateQueries({ queryKey: orgQueryKey('current-member', orgId) }),
      invalidatePreparationQueries(queryClient, orgId),
    ]),
  })
}
