import { useState, useEffect } from 'react'
import { useParams, Link } from 'react-router-dom'
import { NavBar } from '../components/NavBar'
import { ToolCard } from '../components/ToolCard'
import { api } from '../api/client'
import { useAuth } from '../hooks/useAuth'
import type { PublicToolCard, ToolRow } from '../api/types'

export function ToolDetailPage() {
  const { id } = useParams<{ id: string }>()
  const { user } = useAuth()
  const [card, setCard] = useState<PublicToolCard | null>(null)
  const [cardError, setCardError] = useState(false)
  const [tool, setTool] = useState<ToolRow | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (id === undefined) return
    setCard(null)
    setCardError(false)
    api.readToolCard(id).then(setCard).catch(() => setCardError(true))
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
              {user?.role === 'admin' && (
                <Link to={`/admin/cards/${tool.id}`} className="btn btn--secondary">
                  Edit tool card
                </Link>
              )}
              <Link to="/tools" className="btn btn--secondary">
                ← All tools
              </Link>
            </div>
            {card !== null && <ToolCard data={card} name={tool.name} />}
            {cardError && (
              <p className="tools-page__status tools-page__status--error">
                The tool card could not be loaded. Reload the page to try again.
              </p>
            )}
          </>
        )}
      </div>
    </div>
  )
}
