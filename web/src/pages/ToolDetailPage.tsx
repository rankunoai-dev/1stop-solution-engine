import { useState, useEffect } from 'react'
import { useParams, Link } from 'react-router-dom'
import { NavBar } from '../components/NavBar'
import { api } from '../api/client'
import type { ToolRow } from '../api/types'

export function ToolDetailPage() {
  const { id } = useParams<{ id: string }>()
  const [tool, setTool] = useState<ToolRow | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (id === undefined) return
    api
      .listTools()
      .then((all) => {
        const found = all.find((t) => t.id === id) ?? null
        if (found === null) setError('Tool not found.')
        setTool(found)
      })
      .catch((e: unknown) => setError(e instanceof Error ? e.message : 'Failed to load.'))
      .finally(() => setLoading(false))
  }, [id])

  return (
    <div className="page-shell">
      <NavBar />
      <div className="tools-page">
        {loading && <p className="tools-page__status">Loading…</p>}
        {error !== null && (
          <p className="tools-page__status tools-page__status--error">{error}</p>
        )}
        {tool !== null && (
          <>
            <div className="tools-page__header">
              <h1 className="tools-page__title">{tool.name}</h1>
              {tool.summary !== null && (
                <p className="tools-page__subtitle">{tool.summary}</p>
              )}
            </div>
            <div className="tool-detail__actions">
              <Link to={`/chat?tool=${tool.id}`} className="btn btn--primary">
                Chat about {tool.name}
              </Link>
              <Link to={`/solve?tool=${tool.id}`} className="btn btn--secondary">
                Adapt it to my problem
              </Link>
              <Link to="/tools" className="btn btn--secondary">
                ← All tools
              </Link>
            </div>
          </>
        )}
      </div>
    </div>
  )
}
