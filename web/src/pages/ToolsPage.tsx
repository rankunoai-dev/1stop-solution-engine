import { useState, useEffect } from 'react'
import { Link } from 'react-router-dom'
import { NavBar } from '../components/NavBar'
import { api } from '../api/client'
import type { ToolRow } from '../api/types'

export function ToolsPage() {
  const [tools, setTools] = useState<ToolRow[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [query, setQuery] = useState('')

  useEffect(() => {
    api
      .listTools()
      .then(setTools)
      .catch((e: unknown) => setError(e instanceof Error ? e.message : 'Failed to load tools'))
      .finally(() => setLoading(false))
  }, [])

  const filtered = tools.filter(
    (t) =>
      query.trim() === '' ||
      t.name.toLowerCase().includes(query.toLowerCase()) ||
      (t.summary ?? '').toLowerCase().includes(query.toLowerCase()),
  )

  return (
    <div className="page-shell">
      <NavBar />
      <div className="tools-page">
        <div className="tools-page__header">
          <h1 className="tools-page__title">Tools</h1>
          <p className="tools-page__subtitle">Browse all RankUno in-house tools.</p>
        </div>
        <div className="tools-page__search">
          <input
            type="search"
            className="form-input"
            placeholder="Search tools…"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </div>
        {loading && <p className="tools-page__status">Loading…</p>}
        {error !== null && <p className="tools-page__status tools-page__status--error">{error}</p>}
        {!loading && filtered.length === 0 && (
          <p className="tools-page__status">No tools found.</p>
        )}
        <ul className="tools-list">
          {filtered.map((tool) => (
            <li key={tool.id} className="tool-card">
              <div className="tool-card__body">
                <Link to={`/tools/${tool.id}`} className="tool-card__name">
                  {tool.name}
                </Link>
                {tool.summary !== null && (
                  <p className="tool-card__summary">{tool.summary}</p>
                )}
              </div>
              <div className="tool-card__actions">
                <Link to={`/tools/${tool.id}`} className="btn btn--sm btn--secondary">
                  See tool card
                </Link>
                <Link
                  to={`/chat?tool=${tool.id}`}
                  className="btn btn--sm btn--secondary"
                >
                  Ask about this tool
                </Link>
              </div>
            </li>
          ))}
        </ul>
      </div>
    </div>
  )
}
