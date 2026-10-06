import { SafeMarkdown } from './SafeMarkdown'

interface Props {
  role: 'user' | 'assistant'
  text: string
  pending?: boolean
  statusLabel?: string
  isError?: boolean
  abstained?: boolean
  capReached?: boolean
}

export function MessageBubble({
  role,
  text,
  pending = false,
  statusLabel,
  isError = false,
  abstained = false,
  capReached = false,
}: Props) {
  const cls = [
    'message-bubble',
    `message-bubble--${role}`,
    isError ? 'message-bubble--error' : '',
    abstained ? 'message-bubble--abstain' : '',
    capReached ? 'message-bubble--cap' : '',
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
      <div className="message-bubble__text">
        {abstained && (
          <span className="message-bubble__abstain-label">No relevant sources found.</span>
        )}
        {capReached && (
          <span className="message-bubble__cap-label">Daily spend cap reached. Try again tomorrow.</span>
        )}
        {!abstained && !capReached && role === 'assistant' ? (
          <SafeMarkdown text={text} />
        ) : (
          text
        )}
        {pending && <span className="message-bubble__cursor" aria-hidden="true" />}
      </div>
    </div>
  )
}
