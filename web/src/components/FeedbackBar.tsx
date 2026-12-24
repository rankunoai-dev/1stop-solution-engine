import { useState } from 'react'
import { api } from '../api/client'

interface Props {
  messageId: string
  conversationId: string
}

export function FeedbackBar({ messageId, conversationId }: Props) {
  const [rating, setRating] = useState<-1 | 1 | null>(null)
  const [showReason, setShowReason] = useState(false)
  const [reason, setReason] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [submitted, setSubmitted] = useState(false)

  async function submit(r: -1 | 1, note?: string) {
    if (submitted || submitting) return
    setSubmitting(true)
    setRating(r)
    try {
      const trimmed = note?.trim()
      if (trimmed) {
        await api.submitFeedback(conversationId, messageId, r, trimmed)
      } else {
        await api.submitFeedback(conversationId, messageId, r)
      }
      setSubmitted(true)
      setShowReason(false)
    } catch {
      setRating(null)
    } finally {
      setSubmitting(false)
    }
  }

  function handleThumbsDown() {
    if (submitted || submitting) return
    setRating(-1)
    setShowReason(true)
  }

  if (submitted) {
    return <div className="feedback-bar feedback-bar--done">Thanks for your feedback.</div>
  }

  return (
    <div className="feedback-bar">
      <div className="feedback-bar__controls">
        <span className="feedback-bar__label">Was this helpful?</span>
        <button
          type="button"
          className={`feedback-bar__btn${rating === 1 ? ' feedback-bar__btn--active' : ''}`}
          aria-label="Thumbs up"
          disabled={submitting}
          onClick={() => { void submit(1) }}
        >
          👍
        </button>
        <button
          type="button"
          className={`feedback-bar__btn${rating === -1 ? ' feedback-bar__btn--active' : ''}`}
          aria-label="Thumbs down"
          disabled={submitting}
          onClick={handleThumbsDown}
        >
          👎
        </button>
      </div>
      {showReason && (
        <div className="feedback-bar__reason">
          <input
            type="text"
            className="form-input feedback-bar__reason-input"
            aria-label="Feedback reason"
            placeholder="What went wrong? (optional)"
            value={reason}
            maxLength={2000}
            onChange={(e) => setReason(e.target.value)}
            disabled={submitting}
          />
          <button
            type="button"
            className="btn btn--sm btn--primary"
            disabled={submitting}
            onClick={() => { void submit(-1, reason) }}
          >
            Send
          </button>
          <button
            type="button"
            className="btn btn--sm btn--secondary"
            disabled={submitting}
            onClick={() => { setShowReason(false); setRating(null); setReason('') }}
          >
            Cancel
          </button>
        </div>
      )}
    </div>
  )
}
