import type { ReactNode } from 'react'

/** Terminal panel card: 1px border, optional uppercase title label, optional
 *  right-aligned header slot. */
export default function Card({
  title,
  right,
  children,
  className = '',
}: {
  title?: string
  right?: ReactNode
  children: ReactNode
  className?: string
}) {
  return (
    <section className={`panel flex flex-col gap-2 p-3 ${className}`}>
      {(title || right) && (
        <header className="flex items-center justify-between">
          {title ? <div className="label">{title}</div> : <span />}
          {right ?? null}
        </header>
      )}
      {children}
    </section>
  )
}