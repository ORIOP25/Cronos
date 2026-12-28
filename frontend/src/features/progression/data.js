import { useAuth, useOrganization } from '@clerk/react'
import { useQuery } from '@tanstack/react-query'
import { useApiClient } from '../../ApiClientContext'
import { HEAVY_GC_TIME, orgQueryKey } from '../queryKeys'

const DYNAMIC_OPTS = {
  staleTime: 1000 * 60 * 5, // 5 minutos de "frescura"
}

export const useProgression = (enabled = true) => {
  const apiClient = useApiClient()
  const orgId = useOrganization().organization?.id
  const { isLoaded } = useAuth()
  return useQuery({
    queryKey: orgQueryKey('progression', orgId),
    queryFn: async () => apiClient.get('/progression'),
    enabled: Boolean(orgId) && isLoaded && enabled,
    ...DYNAMIC_OPTS,
    gcTime: HEAVY_GC_TIME,
  })
}
