import { useEffect, useState } from 'react'
import { api } from '../../api/client'
import type { QuarantineItem } from '../../api/types'

export default function AdminQuarantinePage() {
  const [items, setItems] = useState<QuarantineItem[]>([])
  const [unresolvedOnly, setUnresolvedOnly] = useState(false)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [resolving, setResolving] = useState<string | null>(null)
  const [noteMap, setNoteMap] = useState<Record<string, string>>({})

  useEffect(() => {
    setLoading(true)
    setError(null)
    api
      .listQuarantine(unresolvedOnly)
      .then(setItems)
      .catch(() => setError('Failed to load quarantine items.'))
      .finally(() => setLoading(false))
  }, [unresolvedOnly])

  async function handleResolve(id: string) {
    setResolving(id)
    try {
      const updated = await api.resolveQuarantine(id, noteMap[id] ?? '')
      setItems(prev => prev.map(item => (item.id === id ? updated : item)))
    } catch {
      setError('Failed to resolve item.')
    } finally {
      setResolving(null)
    }
  }

  return (
    <div className="admin-page">
      <div className="admin-page-header">
        <h1>Quarantine</h1>
        <label className="filter-toggle">
          <input
            type="checkbox"
            checked={unresolvedOnly}
            onChange={e => setUnresolvedOnly(e.target.checked)}
          />
          {' '}Unresolved only
        </label>
      </div>

      {error && <p className="error-message">{error}</p>}

      {loading ? (
        <p>Loading…</p>
      ) : items.length === 0 ? (
        <p className="empty-state">No quarantined files{unresolvedOnly ? ' awaiting resolution' : ''}.</p>
      ) : (
        <div className="admin-table-wrapper">
          <table className="admin-table">
            <thead>
              <tr>
                <th>Path</th>
                <th>Rule</th>
                <th>Line</th>
                <th>Tool</th>
                <th>Quarantined</th>
                <th>Status</th>
                <th>Action</th>
              </tr>
            </thead>
            <tbody>
              {items.map(item => (
                <tr key={item.id}>
                  <td className="mono">{item.path}</td>
                  <td>
                    <span className="card-state card-state--draft">{item.rule}</span>
                  </td>
                  <td>{item.line_number ?? '—'}</td>
                  <td>{item.tool_name ?? '—'}</td>
                  <td>{item.created_at ? new Date(item.created_at).toLocaleDateString() : '—'}</td>
                  <td>
                    {item.resolved_at ? (
                      <span className="card-state card-state--published">resolved</span>
                    ) : (
                      <span className="card-state card-state--none">unresolved</span>
                    )}
                  </td>
                  <td>
                    {!item.resolved_at && (
                      <div className="resolve-cell">
                        <input
                          className="resolve-note"
                          type="text"
                          placeholder="Resolution note (optional)"
                          value={noteMap[item.id] ?? ''}
                          onChange={e =>
                            setNoteMap(prev => ({ ...prev, [item.id]: e.target.value }))
                          }
                        />
                        <button
                          className="btn btn-sm"
                          disabled={resolving === item.id}
                          onClick={() => handleResolve(item.id)}
                        >
                          {resolving === item.id ? 'Resolving…' : 'Resolve'}
                        </button>
                      </div>
                    )}
                    {item.resolved_at && item.resolution_note && (
                      <span className="resolution-note">{item.resolution_note}</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}
