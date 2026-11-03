import { useCallback, useSyncExternalStore } from 'react'

/** Whether a CSS media query matches now; true where matchMedia is unavailable. */
export function useMediaQuery(query) {
  const subscribe = useCallback((onChange) => {
    const list = globalThis.matchMedia?.(query)
    list?.addEventListener('change', onChange)
    return () => list?.removeEventListener('change', onChange)
  }, [query])
  return useSyncExternalStore(subscribe, () => globalThis.matchMedia?.(query).matches ?? true)
}
