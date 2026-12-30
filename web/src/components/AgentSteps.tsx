import type { AgentActivity } from '../api/types'

interface Props {
  activity: AgentActivity[]
  /** True while the agent works: then every step is visible. */
  working: boolean
}

/** What the agent did, in the order it chose. */
export function AgentSteps({ activity, working }: Props) {
  const list = (
    <ol>
      {activity.map((a, i) => (
        <li key={i} aria-current={working && i === activity.length - 1 ? 'step' : undefined}>
          {a.text}
        </li>
      ))}
    </ol>
  )
  if (working) {
    return (
      <div className="agent-steps" aria-live="polite">
        {list}
      </div>
    )
  }
  return (
    <details className="agent-steps">
      <summary>
        How I got here ({activity.length} {activity.length === 1 ? 'step' : 'steps'})
      </summary>
      {list}
    </details>
  )
}
