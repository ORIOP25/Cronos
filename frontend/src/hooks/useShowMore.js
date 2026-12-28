import { useState } from 'react'

/** Reveals a long list in steps: how many rows to show, whether more exist, and the next step. */
export function useShowMore(total, step = 50) {
  const [visibleCount, setVisibleCount] = useState(step)
  return {
    visibleCount,
    hasMore: total > visibleCount,
    showMore: () => setVisibleCount((count) => count + step),
  }
}
