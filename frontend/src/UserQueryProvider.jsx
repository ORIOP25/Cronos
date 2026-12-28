import { useEffect, useMemo } from 'react'
import { useAuth } from '@clerk/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { createQueryClient } from './queryClient'

export function UserQueryProvider({ children }) {
  // Clerk reports undefined while it loads, then null for a visitor: both share the signed-out cache.
  const userId = useAuth({ treatPendingAsSignedOut: false }).userId ?? null
  // eslint-disable-next-line react-hooks/exhaustive-deps -- a new identity replaces the query client
  const queryClient = useMemo(() => createQueryClient(), [userId])

  useEffect(() => () => queryClient.clear(), [queryClient])

  return (
    <QueryClientProvider key={userId ?? 'signed-out'} client={queryClient}>
      {children}
    </QueryClientProvider>
  )
}
