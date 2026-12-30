import { useState, useEffect } from 'react'
import { Link } from 'react-router-dom'
import { NavBar } from '../../components/NavBar'
import { api } from '../../api/client'
import type { CardListItem } from '../../api/types'

const STATE_LABEL: Record<string, string> = {
  none: 'No card',
  draft: 'Draft',
  in_review: 'In review',
  published: 'Published',
}

const STATE_CLASS: Record<string, string> = {
  none: 'card-state--none',
  draft: 'card-state--draft',
  in_review: 'card-state--review',
  published: 'card-state--published',
}

export function AdminCardsPage() {
  const [cards, setCards] = useState<CardListItem[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    api
      .adminCards()
      .then(setCards)
      .catch((e: unknown) =>
        setError(e instanceof Error ? e.message : 'Failed to load cards'),
      )
      .finally(() => setLoading(false))
  }, [])

  return (
    <div className="page-shell">
      <NavBar />
      <div className="admin-page">
        <div className="admin-page__header">
          <h1 className="admin-page__title">Tool Cards</h1>
          <p className="admin-page__subtitle">
            A tool card says what a tool does, what it needs and where to open it. Users read it on
            the tool&rsquo;s page, and the chat uses it to choose tools. Users see it once it is published.
          </p>
        </div>
        {loading && <p className="tools-page__status">Loading…</p>}
        {error !== null && (
          <p className="tools-page__status tools-page__status--error">{error}</p>
        )}
        {!loading && cards.length === 0 && (
          <p className="tools-page__status">No tools found.</p>
        )}
        <table className="admin-table">
          <thead>
            <tr>
              <th>Tool</th>
              <th>Slug</th>
              <th>Card state</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            {cards.map((c) => (
              <tr key={c.tool_id}>
                <td>{c.name}</td>
                <td>
                  <code>{c.slug}</code>
                </td>
                <td>
                  <span className={`card-state ${STATE_CLASS[c.state] ?? ''}`}>
                    {STATE_LABEL[c.state] ?? c.state}
                  </span>
                </td>
                <td>
                  <Link
                    to={`/admin/cards/${c.tool_id}`}
                    className="btn btn--sm btn--secondary"
                  >
                    {c.state === 'none' ? 'Create' : 'Edit'}
                  </Link>
                  <Link
                    to={`/admin/cards/${c.tool_id}/handover`}
                    className="btn btn--sm btn--secondary"
                    style={{ marginLeft: '0.5rem' }}
                  >
                    Handover
                  </Link>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}
