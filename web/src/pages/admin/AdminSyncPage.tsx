import { useEffect, useState, type ChangeEvent, type FormEvent } from 'react'
import { NavBar } from '../../components/NavBar'
import { AdminNav } from '../../components/AdminNav'
import { SourcePicker } from '../../components/SourcePicker'
import { api } from '../../api/client'
import type { SourceStatus, ToolRow } from '../../api/types'

function fmtDate(iso: string | null): string {
  if (iso === null) return 'Never'
  return new Date(iso).toLocaleString()
}

function fmtLocator(src: SourceStatus): string {
  const repo = typeof src.locator.repo === 'string' ? src.locator.repo : null
  const branch = typeof src.locator.branch === 'string' ? src.locator.branch : null
  if (repo !== null) {
    return branch ? `${repo} (${branch})` : repo
  }
  if (typeof src.locator.name === 'string') return src.locator.name
  const entries = Object.entries(src.locator)
  return entries.length > 0 ? entries.map(([k, v]) => `${k}: ${String(v)}`).join(', ') : '—'
}

export function AdminSyncPage() {
  const [sources, setSources] = useState<SourceStatus[]>([])
  const [tools, setTools] = useState<ToolRow[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  // Add Tool form state
  const [showAddTool, setShowAddTool] = useState(false)
  const [toolName, setToolName] = useState('')
  const [toolSlug, setToolSlug] = useState('')
  const [toolSummary, setToolSummary] = useState('')
  const [creatingTool, setCreatingTool] = useState(false)
  const [toolError, setToolError] = useState<string | null>(null)

  // Add Source form state
  const [showAddSource, setShowAddSource] = useState(false)
  const [selectedToolId, setSelectedToolId] = useState('')
  const [place, setPlace] = useState<'github' | 'drive'>('github')
  const [driveFolder, setDriveFolder] = useState('')
  const [repoSlug, setRepoSlug] = useState('')
  const [branch, setBranch] = useState('main')
  const [creatingSource, setCreatingSource] = useState(false)
  const [sourceError, setSourceError] = useState<string | null>(null)

  // CSV import state
  const [importing, setImporting] = useState(false)
  const [importIssues, setImportIssues] = useState<string[]>([])

  // Sync trigger state
  const [syncingAll, setSyncingAll] = useState(false)
  const [syncingIds, setSyncingIds] = useState<Set<string>>(new Set())

  useEffect(() => {
    void load()
  }, [])

  async function load() {
    setLoading(true)
    setError(null)
    try {
      const [sourceList, toolList] = await Promise.all([
        api.adminSources(),
        api.listTools(),
      ])
      setSources(sourceList)
      setTools(toolList)
      if (toolList.length > 0 && selectedToolId === '') {
        setSelectedToolId(toolList[0].id)
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load sync status')
    } finally {
      setLoading(false)
    }
  }

  async function handleCreateTool(e: FormEvent) {
    e.preventDefault()
    setToolError(null)
    setCreatingTool(true)
    try {
      const created = await api.createTool({
        name: toolName.trim(),
        slug: toolSlug.trim() || undefined,
        summary: toolSummary.trim() || undefined,
      })
      setTools((prev) => [...prev, created])
      setSelectedToolId(created.id)
      setToolName('')
      setToolSlug('')
      setToolSummary('')
      setShowAddTool(false)
      setShowAddSource(true)
      setNotice(`Tool "${created.name}" registered.`)
    } catch (err) {
      setToolError(err instanceof Error ? err.message : 'Failed to create tool')
    } finally {
      setCreatingTool(false)
    }
  }

  async function handleCreateSource(e: FormEvent) {
    e.preventDefault()
    setSourceError(null)
    setCreatingSource(true)
    try {
      const created = await api.createSource({
        tool_id: selectedToolId,
        ...(place === 'drive'
          ? { drive_folder: driveFolder.trim() }
          : { repo: repoSlug.trim(), branch: branch.trim() || 'main' }),
      })
      setSources((prev) => [...prev, created])
      setRepoSlug('')
      setDriveFolder('')
      setBranch('main')
      setShowAddSource(false)
      setNotice(`Source "${fmtLocator(created)}" added. The first sync has started.`)
    } catch (err) {
      setSourceError(err instanceof Error ? err.message : 'Failed to add source')
    } finally {
      setCreatingSource(false)
    }
  }

  async function handleImport(e: ChangeEvent<HTMLInputElement>) {
    const input = e.target
    const file = input.files?.[0]
    if (file === undefined) return
    setImporting(true)
    setError(null)
    setNotice(null)
    setImportIssues([])
    try {
      const res = await api.importTools(await file.text())
      await load()
      setImportIssues(res.issues)
      setNotice(
        `Imported ${res.tools} tool${res.tools === 1 ? '' : 's'} and started ` +
          `${res.syncs_started} sync${res.syncs_started === 1 ? '' : 's'}.`,
      )
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to import the file')
    } finally {
      input.value = '' // so the same file can be chosen again
      setImporting(false)
    }
  }

  async function handleSyncAll() {
    setSyncingAll(true)
    setError(null)
    setNotice(null)
    setImportIssues([])
    try {
      const res = await api.syncAll()
      setNotice(
        res.enqueued === 0
          ? 'No active sources to sync.'
          : `Queued ${res.enqueued} sync job${res.enqueued === 1 ? '' : 's'}.`,
      )
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to trigger sync')
    } finally {
      setSyncingAll(false)
    }
  }

  async function handleSyncOne(sourceId: string) {
    setSyncingIds((prev) => new Set(prev).add(sourceId))
    setError(null)
    setNotice(null)
    setImportIssues([])
    try {
      await api.syncSource(sourceId)
      setNotice('Sync started. Press Refresh to see the result, or open Jobs.')
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to trigger source sync')
    } finally {
      setSyncingIds((prev) => {
        const next = new Set(prev)
        next.delete(sourceId)
        return next
      })
    }
  }

  const unused = tools.filter((t) => !sources.some((source) => source.tool_id === t.id))

  return (
    <div className="page-shell">
      <NavBar />
      <div className="admin-page">
        <div className="admin-page__header">
          <h1 className="admin-page__title">Admin</h1>
        </div>
        <AdminNav />

        <div
          style={{
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            gap: 'var(--space-3)',
            flexWrap: 'wrap',
            marginBottom: 'var(--space-4)',
          }}
        >
          <h2 style={{ fontSize: '1rem', fontWeight: 600 }}>
            Sources &amp; Sync ({sources.length})
          </h2>
          <div style={{ display: 'flex', gap: 'var(--space-2)', flexWrap: 'wrap' }}>
            <button
              type="button"
              className="btn btn--secondary btn--sm"
              onClick={() => {
                setShowAddTool((v) => !v)
                setToolError(null)
              }}
            >
              {showAddTool ? 'Close Tool Form' : '+ Add Tool'}
            </button>
            <button
              type="button"
              className="btn btn--secondary btn--sm"
              onClick={() => {
                setShowAddSource((v) => !v)
                setSourceError(null)
              }}
            >
              {showAddSource ? 'Close Source Form' : '+ Add Source'}
            </button>
            <label className="btn btn--secondary btn--sm">
              {importing ? 'Importing…' : 'Import CSV'}
              <input
                type="file"
                accept=".csv,text/csv"
                aria-label="Import tools from a CSV file"
                style={{ display: 'none' }}
                disabled={importing}
                onChange={(e) => { void handleImport(e) }}
              />
            </label>
            <button
              type="button"
              className="btn btn--secondary btn--sm"
              onClick={() => { void load() }}
            >
              Refresh
            </button>
            <button
              type="button"
              className="btn btn--primary btn--sm"
              disabled={syncingAll || sources.length === 0}
              onClick={() => { void handleSyncAll() }}
            >
              {syncingAll ? 'Syncing…' : 'Sync All Active'}
            </button>
          </div>
        </div>

        {notice !== null && (
          <p
            role="status"
            style={{
              marginBottom: 'var(--space-4)',
              padding: 'var(--space-3)',
              borderRadius: 'var(--radius-sm)',
              border: '1px solid var(--color-border)',
              background: 'var(--color-surface)',
              fontSize: '0.875rem',
            }}
          >
            {notice}
          </p>
        )}

        {!loading && unused.length > 0 && (
          <p className="multi-select__note">
            Tools without a source: {unused.map((t) => t.name).join(', ')}. They are not offered
            in the chat until they have documents.
          </p>
        )}

        {importIssues.length > 0 && (
          <ul className="form-error" style={{ paddingLeft: 20 }}>
            {importIssues.map((issue) => (
              <li key={issue}>{issue}</li>
            ))}
          </ul>
        )}

        {showAddTool && (
          <form
            onSubmit={(e) => { void handleCreateTool(e) }}
            style={{
              marginBottom: 'var(--space-4)',
              padding: 'var(--space-4)',
              border: '1px solid var(--color-border)',
              borderRadius: 'var(--radius-md)',
              background: 'var(--color-surface)',
              display: 'grid',
              gap: 'var(--space-3)',
            }}
          >
            <h3 style={{ fontSize: '0.9375rem', fontWeight: 600 }}>Register Tool</h3>
            <div className="form-group">
              <label htmlFor="tool-name" className="form-label">Tool name</label>
              <input
                id="tool-name"
                className="form-input"
                required
                placeholder="e.g. Rank Engine"
                value={toolName}
                onChange={(e) => setToolName(e.target.value)}
              />
            </div>
            <div className="form-group">
              <label htmlFor="tool-slug" className="form-label">Slug (optional)</label>
              <input
                id="tool-slug"
                className="form-input"
                placeholder="auto-generated from name if blank"
                value={toolSlug}
                onChange={(e) => setToolSlug(e.target.value)}
              />
            </div>
            <div className="form-group">
              <label htmlFor="tool-summary" className="form-label">Summary (optional)</label>
              <input
                id="tool-summary"
                className="form-input"
                placeholder="Short description of what the tool does"
                value={toolSummary}
                onChange={(e) => setToolSummary(e.target.value)}
              />
            </div>
            {toolError !== null && <p className="form-error">{toolError}</p>}
            <div>
              <button type="submit" className="btn btn--primary btn--sm" disabled={creatingTool}>
                {creatingTool ? 'Saving…' : 'Create Tool'}
              </button>
            </div>
          </form>
        )}

        {showAddSource && (
          <div
            style={{
              marginBottom: 'var(--space-4)',
              padding: 'var(--space-4)',
              border: '1px solid var(--color-border)',
              borderRadius: 'var(--radius-md)',
              background: 'var(--color-surface)',
              display: 'grid',
              gap: 'var(--space-3)',
            }}
          >
            <h3 style={{ fontSize: '0.9375rem', fontWeight: 600 }}>Add Sources</h3>
            {tools.length === 0 ? (
              <p style={{ fontSize: '0.875rem', color: 'var(--color-text-muted)' }}>
                Create a tool first before adding a source.
              </p>
            ) : (
              <>
                <div className="form-group">
                  <label htmlFor="source-tool" className="form-label">Tool</label>
                  <select
                    id="source-tool"
                    className="form-select"
                    value={selectedToolId}
                    onChange={(e) => setSelectedToolId(e.target.value)}
                    required
                  >
                    {tools.map((t) => (
                      <option key={t.id} value={t.id}>
                        {t.name} ({t.slug})
                      </option>
                    ))}
                  </select>
                </div>
                <SourcePicker
                  key={selectedToolId}
                  toolId={selectedToolId}
                  sources={sources}
                  onAdded={(text) => {
                    setNotice(text)
                    void load()
                  }}
                />
                <details>
                <summary className="form-label">Not in the lists? Add one by its address</summary>
                <form className="address-form" onSubmit={(e) => { void handleCreateSource(e) }}>
                <div className="form-group">
                  <label htmlFor="source-place" className="form-label">Documents are in</label>
                  <select
                    id="source-place"
                    className="form-select"
                    value={place}
                    onChange={(e) => setPlace(e.target.value === 'drive' ? 'drive' : 'github')}
                  >
                    <option value="github">GitHub repository</option>
                    <option value="drive">Google Drive folder</option>
                  </select>
                </div>
                {place === 'drive' ? (
                  <div className="form-group">
                    <label htmlFor="source-folder" className="form-label">Drive folder address</label>
                    <input
                      id="source-folder"
                      className="form-input"
                      required
                      placeholder="https://drive.google.com/drive/folders/…"
                      value={driveFolder}
                      onChange={(e) => setDriveFolder(e.target.value)}
                    />
                    <p style={{ fontSize: '0.8125rem', color: 'var(--color-text-muted)' }}>
                      Share the folder with the app’s Google service account first.
                    </p>
                  </div>
                ) : (
                <>
                <div className="form-group">
                  <label htmlFor="source-repo" className="form-label">GitHub Repository</label>
                  <input
                    id="source-repo"
                    className="form-input"
                    required
                    placeholder="owner/repo or https://github.com/owner/repo"
                    value={repoSlug}
                    onChange={(e) => setRepoSlug(e.target.value)}
                  />
                </div>
                <div className="form-group">
                  <label htmlFor="source-branch" className="form-label">Branch</label>
                  <input
                    id="source-branch"
                    className="form-input"
                    placeholder="main"
                    value={branch}
                    onChange={(e) => setBranch(e.target.value)}
                  />
                </div>
                </>
                )}
                {sourceError !== null && <p className="form-error">{sourceError}</p>}
                <div>
                  <button type="submit" className="btn btn--primary btn--sm" disabled={creatingSource}>
                    {creatingSource ? 'Adding…' : 'Add Source'}
                  </button>
                </div>
                </form>
                </details>
              </>
            )}
          </div>
        )}

        {loading && <p style={{ color: 'var(--color-text-muted)' }}>Loading…</p>}
        {error !== null && <p className="form-error">{error}</p>}

        {!loading && (
          <div className="data-table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Tool</th>
                  <th>Kind</th>
                  <th>Source</th>
                  <th>Status</th>
                  <th>Last Revision</th>
                  <th>Last Synced</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {sources.map((src) => (
                  <tr key={src.id}>
                    <td>{src.tool_name ?? (src.kind === 'drive_registry' ? 'Tool list (CSV or Google Drive)' : '—')}</td>
                    <td style={{ fontFamily: 'var(--font-mono)', fontSize: '0.8125rem' }}>{src.kind}</td>
                    <td style={{ fontFamily: 'var(--font-mono)', fontSize: '0.8125rem' }}>{fmtLocator(src)}</td>
                    <td>
                      <span className={`badge badge--${src.status}`}>{src.status}</span>
                      {src.status_detail && (
                        <div
                          style={{
                            fontSize: '0.75rem',
                            color: src.status === 'active' ? 'var(--color-text-muted)' : 'var(--color-error)',
                          }}
                        >
                          {src.status_detail}
                        </div>
                      )}
                      {src.tool_id !== null && src.last_synced_at !== null && !src.has_index_document && (
                        <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)' }}>
                          No index document. Ask the owner to add 1stop.md.
                        </div>
                      )}
                    </td>
                    <td
                      title={src.last_revision ?? undefined}
                      style={{ fontFamily: 'var(--font-mono)', fontSize: '0.8125rem' }}
                    >
                      {src.last_revision ? src.last_revision.slice(0, 8) : '—'}
                    </td>
                    <td>{fmtDate(src.last_synced_at)}</td>
                    <td>
                      <button
                        type="button"
                        className="btn btn--secondary btn--sm"
                        disabled={syncingIds.has(src.id)}
                        onClick={() => { void handleSyncOne(src.id) }}
                      >
                        {syncingIds.has(src.id) ? 'Syncing…' : 'Sync Now'}
                      </button>
                    </td>
                  </tr>
                ))}
                {sources.length === 0 && (
                  <tr>
                    <td colSpan={7} style={{ textAlign: 'center', color: 'var(--color-text-muted)' }}>
                      No sources configured yet. Add a tool and a source above.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  )
}
