import { useState } from 'react'
import { api } from '../api/client'

interface Props {
  messageId: string
  conversationId: string
}

export function FeedbackBar({ messageId: _messageId, conversationId }: Props) {
  const [rating, setRating] = useState<-1 | 1 | null>(null)
  const [submitted, setSubmitted] = useState(false)

  async function handleRate(r: -1 | 1) {
    if (submitted) return
    setRating(r)
    try {
      await api.submitFeedback(conversationId, r)
      setSubmitted(true)
    } catch {
      setRating(null)
    }
  }

  if (submitted) {
    return <div className="feedback-bar feedback-bar--done">Thanks for your feedback.</div>
  }

  return (
    <div className="feedback-bar">
      <span className="feedback-bar__label">Was this helpful?</span>
      <button
        type="button"
        className={`feedback-bar__btn${rating === 1 ? ' feedback-bar__btn--active' : ''}`}
        aria-label="Thumbs up"
        onClick={() => { void handleRate(1) }}
      >
        👍
      </button>
      <button
        type="button"
        className={`feedback-bar__btn${rating === -1 ? ' feedback-bar__btn--active' : ''}`}
        aria-label="Thumbs down"
        onClick={() => { void handleRate(-1) }}
      >
        👎
      </button>
    </div>
  )
}
