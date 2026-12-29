import { useQuery } from '@tanstack/react-query'
import { useOrganization, useAuth } from '@clerk/react'
import { useApiClient } from '../../ApiClientContext'
import { DYNAMIC_OPTS, invalidateOrgQueries, orgQueryKey } from '../queryKeys'

export function invalidatePreparationQueries(queryClient, orgId) {
  return invalidateOrgQueries(queryClient, orgId, [
    'dashboard',
    'readiness-bases',
    'scheduler-prevalidation',
    'scheduler-status',
  ])
}

export function usePrevalidation({ enabled = true, strategy = 'COMPLETE_GENERATION' } = {}) {
  const apiClient = useApiClient()
  const orgId = useOrganization().organization?.id
  const { isLoaded } = useAuth()
  return useQuery({
    queryKey: orgQueryKey('scheduler-prevalidation', orgId, strategy),
    queryFn: async () => apiClient.get('/readiness/prevalidation', { params: { strategy } }),
    enabled: Boolean(orgId) && isLoaded && enabled,
    ...DYNAMIC_OPTS,
  })
}
