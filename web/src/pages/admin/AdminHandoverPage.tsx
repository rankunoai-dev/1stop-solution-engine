import { useState, useEffect } from 'react'
import { useParams, Link } from 'react-router-dom'
import { NavBar } from '../../components/NavBar'
import { api } from '../../api/client'
import type { HandoverState } from '../../api/types'

export function AdminHandoverPage() {
  const { toolId } = useParams<{ toolId: string }>()
  const [state, setState] = useState<HandoverState | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [answers, setAnswers] = useState<Record<string, string>>({})
  const [saving, setSaving] = useState<string | null>(null)
  const [saved, setSaved] = useState<Record<string, boolean>>({})

  useEffect(() => {
    if (toolId === undefined) return
    api
      .getHandover(toolId)
      .then((s) => {
        setState(s)
        const init: Record<string, string> = {}
        for (const q of s.questions) {
          init[q.key] = q.answer ?? ''
        }
        setAnswers(init)
      })
      .catch((e: unknown) => setError(e instanceof Error ? e.message : 'Failed to load'))
      .finally(() => setLoading(false))
  }, [toolId])

  async function handleSave(key: string) {
    if (toolId === undefined) return
    setSaving(key)
    try {
      const result = await api.saveHandoverAnswer(toolId, key, answers[key] ?? '')
      setSaved((prev) => ({ ...prev, [key]: true }))
      setState((prev) =>
        prev !== null ? { ...prev, complete: result.complete } : prev,
      )
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Save failed')
    } finally {
      setSaving(null)
    }
  }

  return (
    <div className="page-shell">
      <NavBar />
      <div className="admin-page">
        <div className="admin-page__header">
          <Link to={`/admin/cards/${toolId ?? ''}`} className="btn btn--sm btn--secondary">
            ← Back to card
          </Link>
          <h1 className="admin-page__title">Handover Questionnaire</h1>
          {state !== null && (
            <p className="admin-page__subtitle">
              {state.complete
                ? '✓ All questions answered'
                : `${state.questions.filter((q) => q.answer !== null).length} / ${state.questions.length} answered`}
            </p>
          )}
        </div>

        {loading && <p className="tools-page__status">Loading…</p>}
        {error !== null && (
          <p className="tools-page__status tools-page__status--error">{error}</p>
        )}

        {state !== null && !loading && (
          <div className="handover-form">
            {state.questions.map((q) => (
              <div key={q.key} className="handover-form__question">
                <label className="handover-form__label" htmlFor={`q-${q.key}`}>
                  {q.question}
                  {saved[q.key] === true && (
                    <span className="handover-form__saved"> ✓ saved</span>
                  )}
                </label>
                <textarea
                  id={`q-${q.key}`}
                  className="form-input handover-form__textarea"
                  rows={4}
                  value={answers[q.key] ?? ''}
                  onChange={(e) =>
                    setAnswers((prev) => ({ ...prev, [q.key]: e.target.value }))
                  }
                  disabled={saving === q.key}
                />
                <button
                  type="button"
                  className="btn btn--sm btn--primary"
                  onClick={() => { void handleSave(q.key) }}
                  disabled={saving === q.key || (answers[q.key] ?? '').trim() === ''}
                >
                  {saving === q.key ? 'Saving…' : 'Save answer'}
                </button>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
