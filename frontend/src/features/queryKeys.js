export const EPHEMERAL_GC_TIME = 60_000
export const HEAVY_GC_TIME = 120_000

export const DYNAMIC_OPTS = {
  staleTime: 5 * 60 * 1000,
}

// Public link keys can carry the previous organization at index 1 and must survive a switch.
const SHARED_PUBLIC_ROOTS = new Set(['public-timetable', 'public-free-rooms'])

export function orgQueryKey(resource, orgId, ...scope) {
  return [resource, orgId, ...scope]
}

export function invalidateOrgQueries(queryClient, orgId, resources) {
  if (!orgId) return Promise.resolve()

  return Promise.all(resources.map((resource) => queryClient.invalidateQueries({
    queryKey: orgQueryKey(resource, orgId),
  })))
}

export function removeOrgQueries(queryClient, orgId) {
  if (!orgId) return
  queryClient.removeQueries({
    predicate: (query) => query.queryKey[1] === orgId
      && !SHARED_PUBLIC_ROOTS.has(query.queryKey[0]),
  })
}
