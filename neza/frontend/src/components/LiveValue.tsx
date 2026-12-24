import { useEffect, useRef, useState } from 'react'

/**
 * A number that flashes green or red for a moment when it changes.
 *
 * Streamed prices replace their value silently every second, so without this
 * you cannot tell an update from a redraw.
 */
export default function LiveValue({
  value,
  format,
  className = '',
}: {
  value: number
  format: (n: number) => string
  className?: string
}) {
  const previous = useRef(value)
  const [flash, setFlash] = useState<'up' | 'down' | null>(null)

  useEffect(() => {
    const before = previous.current
    previous.current = value
    if (value === before) return

    setFlash(value > before ? 'up' : 'down')
    const id = window.setTimeout(() => setFlash(null), 650)
    return () => window.clearTimeout(id)
  }, [value])

  const tone = flash === 'up' ? 'flash-up' : flash === 'down' ? 'flash-down' : ''
  return <span className={`num ${tone} ${className}`}>{format(value)}</span>
}
