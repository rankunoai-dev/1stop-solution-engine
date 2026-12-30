import { SafeMarkdown } from './SafeMarkdown'
import { AgentSteps } from './AgentSteps'
import { PlanCard } from './PlanCard'
import type { AgentActivity, CitationItem, Plan } from '../api/types'

interface Props {
  role: 'user' | 'assistant'
  text: string
  pending?: boolean
  statusLabel?: string
  isError?: boolean
  abstained?: boolean
  capReached?: boolean
  capScope?: string | null
  citations?: CitationItem[]
  plan?: Plan | null
  activity?: AgentActivity[]
}

function capMessage(scope: string | null | undefined): string {
  switch (scope) {
    case 'month':
      return 'Monthly spend cap reached. Try again next month.'
    case 'kill_switch':
      return 'Assistant is temporarily paused by an admin.'
    default:
      return 'Daily spend cap reached. Try again tomorrow.'
  }
}

export function MessageBubble({
  role,
  text,
  pending = false,
  statusLabel,
  isError = false,
  abstained = false,
  capReached = false,
  capScope = null,
  citations = [],
  plan = null,
  activity = [],
}: Props) {
  const cls = [
    'message-bubble',
    `message-bubble--${role}`,
    isError ? 'message-bubble--error' : '',
    abstained ? 'message-bubble--abstain' : '',
    capReached ? 'message-bubble--cap' : '',
    plan !== null ? 'message-bubble--plan' : '',
  ]
    .filter(Boolean)
    .join(' ')

  return (
    <div className={cls}>
      <div className="message-bubble__meta">
        <span className="message-bubble__role">{role === 'user' ? 'You' : '1Stop'}</span>
        {pending && statusLabel !== undefined && (
          <span className="message-bubble__status">{statusLabel}</span>
        )}
      </div>
      {activity.length > 0 && <AgentSteps activity={activity} working={pending} />}
      <div className="message-bubble__text">
        {abstained && text === '' && (
          <span className="message-bubble__abstain-label">No relevant sources found.</span>
        )}
        {capReached && (
          <span className="message-bubble__cap-label">{capMessage(capScope)}</span>
        )}
        {plan !== null ? (
          <PlanCard plan={plan} />
        ) : !capReached && role === 'assistant' ? (
          <SafeMarkdown text={text} citations={citations} />
        ) : (
          text
        )}
        {pending && <span className="message-bubble__cursor" aria-hidden="true" />}
      </div>
    </div>
  )
}
