import { useEffect, useState } from 'react'
import { api } from '../../api/client'
import type { AuditRow } from '../../api/types'

export default function AdminAuditPage() {
  const [rows, setRows] = useState<AuditRow[]>([])
  const [actionFilter, setActionFilter] = useState('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    setLoading(true)
    setError(null)
    api
      .listAudit(actionFilter || undefined)
      .then(setRows)
      .catch(() => setError('Failed to load audit log.'))
      .finally(() => setLoading(false))
  }, [actionFilter])

  return (
    <div className="admin-page">
      <div className="admin-page-header">
        <h1>Audit Log</h1>
        <input
          className="filter-input"
          type="text"
          placeholder="Filter by action prefix…"
          value={actionFilter}
          onChange={e => setActionFilter(e.target.value)}
        />
      </div>

      {error && <p className="error-message">{error}</p>}

      {loading ? (
        <p>Loading…</p>
      ) : rows.length === 0 ? (
        <p className="empty-state">No audit entries{actionFilter ? ` matching "${actionFilter}"` : ''}.</p>
      ) : (
        <div className="admin-table-wrapper">
          <table className="admin-table audit-table">
            <thead>
              <tr>
                <th>#</th>
                <th>Time</th>
                <th>Actor</th>
                <th>Action</th>
                <th>Target</th>
                <th>Detail</th>
              </tr>
            </thead>
            <tbody>
              {rows.map(row => (
                <tr key={row.id}>
                  <td className="mono">{row.id}</td>
                  <td>{row.at ? new Date(row.at).toLocaleString() : '—'}</td>
                  <td>
                    {row.actor_email ? (
                      <span title={row.actor_user_id ?? undefined}>{row.actor_email}</span>
                    ) : (
                      <span className="system-actor">system</span>
                    )}
                  </td>
                  <td>
                    <span className="audit-action">{row.action}</span>
                  </td>
                  <td className="mono">{row.target}</td>
                  <td>
                    {Object.keys(row.detail).length > 0 ? (
                      <details className="audit-detail">
                        <summary>detail</summary>
                        <pre>{JSON.stringify(row.detail, null, 2)}</pre>
                      </details>
                    ) : (
                      '—'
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
