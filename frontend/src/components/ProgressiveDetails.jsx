import { useState } from 'react'

/**
 * Native <details> that mounts its body only when opened.
 * After the first open the body stays mounted (hidden when closed) to keep form and focus state.
 */
export default function ProgressiveDetails({
  open: forcedOpen = false,
  className,
  summary,
  children,
  ...rest
}) {
  const [expanded, setExpanded] = useState(false)
  const [revealed, setRevealed] = useState(false)
  const isOpen = forcedOpen || expanded

  return (
    <details {...rest} className={className} open={isOpen || undefined}>
      <summary
        onClick={(event) => {
          event.preventDefault()
          if (forcedOpen) return
          const next = !expanded
          setExpanded(next)
          if (next) setRevealed(true)
        }}
      >
        {summary}
      </summary>
      {(isOpen || revealed) && children}
    </details>
  )
}
