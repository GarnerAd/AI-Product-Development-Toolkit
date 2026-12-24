import { Component, type ErrorInfo, type ReactNode } from 'react'

/**
 * Contain a rendering error to the pane it came from.
 *
 * React unmounts the whole tree on an uncaught render error, which leaves an
 * empty `#root` on a near-black body — the terminal simply goes black. Every
 * open tab stays mounted while hidden, so a fault in a background screen used
 * to blank the pane the operator was actually watching. This keeps the rest of
 * the dashboard alive and says which screen failed.
 */
export default class ErrorBoundary extends Component<
  { label: string; children: ReactNode },
  { error: Error | null }
> {
  state = { error: null as Error | null }

  static getDerivedStateFromError(error: Error) {
    return { error }
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    // Full stack stays in the console; the pane shows the one-line message.
    console.error(`[${this.props.label}] screen crashed`, error, info.componentStack)
  }

  render() {
    if (!this.state.error) return this.props.children
    return (
      <div className="flex h-full items-center justify-center p-6">
        <div className="panel max-w-lg border-neg p-4 font-mono text-xs">
          <div className="mb-2 text-neg">{this.props.label} crashed</div>
          <div className="mb-3 break-words text-dim">{this.state.error.message}</div>
          <button
            onClick={() => this.setState({ error: null })}
            className="border border-edge px-2 py-0.5 text-dim hover:text-fg"
          >
            Retry
          </button>
        </div>
      </div>
    )
  }
}
