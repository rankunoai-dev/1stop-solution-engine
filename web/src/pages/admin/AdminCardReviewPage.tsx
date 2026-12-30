import { useState, useEffect } from 'react'
import { useParams, Link } from 'react-router-dom'
import { NavBar } from '../../components/NavBar'
import { api, ApiError } from '../../api/client'
import type { CardDetail } from '../../api/types'

const LIST_FIELDS = ['entry_points', 'capabilities', 'guardrails', 'limitations'] as const

const CARD_FIELDS = [
  { key: 'problem', label: 'What it is for', help: 'The problem it solves, in one or two sentences.' },
  { key: 'link', label: 'Link', help: 'Where users open the tool. It must start with https://. Not the GitHub page.' },
  { key: 'capabilities', label: 'What it can do', help: 'One per line, such as: Remove duplicate rows.' },
  { key: 'limitations', label: 'What it cannot do', help: 'One per line. The chat relies on this to make honest plans.' },
  { key: 'inputs', label: 'What you give it', help: 'Such as: One CSV file.' },
  { key: 'outputs', label: 'What you get', help: 'Such as: A clean copy of the file.' },
  { key: 'guardrails', label: 'What it must never do', help: 'One per line.' },
  { key: 'stack', label: 'Built with', help: 'Such as: Python 3.11. Write "Claude skill" if it is used inside a Claude chat.' },
  { key: 'how_to_run', label: 'How developers run it', help: 'Commands and setup. Users never need this.' },
  { key: 'entry_points', label: 'Main files or commands', help: 'One per line, for developers.' },
] as const

const STATE_HELP: Record<string, string> = {
  draft: 'Draft: fill in the fields, then submit it for review. Users do not see it yet.',
  in_review: 'In review: check the text, then approve it to publish it.',
  published: 'Published: users see this card. To change it, choose "Edit again" at the bottom.',
}

export function AdminCardReviewPage() {
  const { toolId } = useParams<{ toolId: string }>()
  const [card, setCard] = useState<CardDetail | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [msg, setMsg] = useState<string | null>(null)

  // Local edit state — free-text per field
  const [fields, setFields] = useState<Record<string, string>>({})

  useEffect(() => {
    if (toolId === undefined) return
    api
      .getCard(toolId)
      .then((d) => {
        setCard(d)
        const initial: Record<string, string> = {}
        for (const { key } of CARD_FIELDS) {
          const value = (d.card as Record<string, unknown>)[key]
          initial[key] = Array.isArray(value) ? value.join('\n') : String(value ?? '')
        }
        setFields(initial)
      })
      .catch((e: unknown) => {
        if (e instanceof ApiError && e.status === 404 && e.message !== 'Tool not found') {
          // No card yet — start empty
          setCard({ tool_id: toolId, state: 'draft', card: {}, evidence: {}, drafted_model: null, version: 0 })
        } else {
          setError(e instanceof Error ? e.message : 'Failed to load')
        }
      })
      .finally(() => setLoading(false))
  }, [toolId])

  async function saveForm(id: string) {
    const cardPayload: Record<string, unknown> = {}
    for (const { key } of CARD_FIELDS) cardPayload[key] = fields[key] ?? ''
    for (const key of LIST_FIELDS) {
      cardPayload[key] = (fields[key] ?? '')
        .split('\n')
        .map((line) => line.trim())
        .filter((line) => line !== '')
    }
    await api.updateCard(id, cardPayload, card?.evidence ?? {})
  }

  async function handleSave() {
    if (toolId === undefined) return
    setSaving(true)
    setMsg(null)
    try {
      await saveForm(toolId)
      setMsg('Saved.')
    } catch (e: unknown) {
      setMsg(e instanceof Error ? e.message : 'Save failed')
    } finally {
      setSaving(false)
    }
  }

  async function handleSubmit() {
    if (toolId === undefined) return
    setSaving(true)
    setMsg(null)
    try {
      // The server submits what is stored, so save what is on screen first.
      await saveForm(toolId)
      await api.submitCard(toolId)
      setCard((prev) => prev ? { ...prev, state: 'in_review' } : prev)
      setMsg('Submitted for review.')
    } catch (e: unknown) {
      setMsg(e instanceof Error ? e.message : 'Submit failed')
    } finally {
      setSaving(false)
    }
  }

  async function handleApprove() {
    if (toolId === undefined) return
    setSaving(true)
    setMsg(null)
    try {
      await api.approveCard(toolId)
      setCard((prev) => prev ? { ...prev, state: 'published' } : prev)
      setMsg('Card published.')
    } catch (e: unknown) {
      setMsg(e instanceof Error ? e.message : 'Approve failed')
    } finally {
      setSaving(false)
    }
  }

  async function handleRevise() {
    if (toolId === undefined) return
    setSaving(true)
    setMsg(null)
    try {
      await api.reviseCard(toolId)
      setCard((prev) => prev ? { ...prev, state: 'draft' } : prev)
      setMsg('Card is a draft again.')
    } catch (e: unknown) {
      setMsg(e instanceof Error ? e.message : 'Could not reopen the card')
    } finally {
      setSaving(false)
    }
  }

  const isDraft = card?.state === 'draft' || card?.state === undefined
  const isInReview = card?.state === 'in_review'

  return (
    <div className="page-shell">
      <NavBar />
      <div className="admin-page">
        <div className="admin-page__header">
          <Link to="/admin/cards" className="btn btn--sm btn--secondary">
            ← All cards
          </Link>
          <h1 className="admin-page__title">Tool Card</h1>
          {card !== null && (
            <p className="admin-page__subtitle">
              {STATE_HELP[card.state] ?? `State: ${card.state}`}
            </p>
          )}
        </div>

        {loading && <p className="tools-page__status">Loading…</p>}
        {error !== null && (
          <p className="tools-page__status tools-page__status--error">{error}</p>
        )}
        {msg !== null && <p className="tools-page__status">{msg}</p>}

        {card !== null && !loading && (
          <div className="card-form">
            {CARD_FIELDS.map(({ key, label, help }) => (
              <div key={key} className="card-form__field">
                <label className="card-form__label" htmlFor={`field-${key}`}>
                  {label}
                  {card.evidence[key] !== undefined && String(card.evidence[key]).length > 0 && (
                    <span className="card-form__evidence">
                      {' '}
                      (evidence: {String(card.evidence[key])})
                    </span>
                  )}
                </label>
                <p id={`help-${key}`} className="card-form__evidence">
                  {help}
                </p>
                <textarea
                  id={`field-${key}`}
                  aria-describedby={`help-${key}`}
                  className="form-input card-form__textarea"
                  value={fields[key] ?? ''}
                  onChange={(e) => setFields((prev) => ({ ...prev, [key]: e.target.value }))}
                  disabled={!isDraft || saving}
                  rows={3}
                />
              </div>
            ))}

            <div className="card-form__actions">
              <Link to={`/tools/${toolId ?? ''}`} className="btn btn--secondary">
                See the tool&rsquo;s page
              </Link>
              {isDraft && (
                <>
                  <button
                    type="button"
                    className="btn btn--primary"
                    onClick={() => { void handleSave() }}
                    disabled={saving}
                  >
                    {saving ? 'Saving…' : 'Save draft'}
                  </button>
                  <button
                    type="button"
                    className="btn btn--secondary"
                    onClick={() => { void handleSubmit() }}
                    disabled={saving}
                  >
                    Submit for review
                  </button>
                </>
              )}
              {isInReview && (
                <button
                  type="button"
                  className="btn btn--primary"
                  onClick={() => { void handleApprove() }}
                  disabled={saving}
                >
                  {saving ? 'Approving…' : 'Approve & publish'}
                </button>
              )}
              {!isDraft && (
                <button
                  type="button"
                  className="btn btn--secondary"
                  onClick={() => { void handleRevise() }}
                  disabled={saving}
                >
                  Edit again
                </button>
              )}
              <Link
                to={`/admin/cards/${toolId ?? ''}/handover`}
                className="btn btn--secondary"
              >
                Handover form →
              </Link>
            </div>
          </div>
        )}
      </div>
    </div>
  )
}
