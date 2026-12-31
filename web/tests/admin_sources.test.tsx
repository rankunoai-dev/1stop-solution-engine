import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { AdminSyncPage } from '../src/pages/admin/AdminSyncPage'
import { api } from '../src/api/client'
import type { SourceStatus, ToolRow } from '../src/api/types'

vi.mock('../src/hooks/useAuth', () => ({
  useAuth: () => ({
    user: { id: 'u-1', email: 'admin@rankuno.com', role: 'admin', display_name: 'Admin' },
    logout: vi.fn(),
  }),
}))

vi.mock('../src/api/client', () => ({
  api: {
    adminSources: vi.fn(),
    listTools: vi.fn(),
    createTool: vi.fn(),
    createSource: vi.fn(),
    syncAll: vi.fn(),
    syncSource: vi.fn(),
    importTools: vi.fn(),
    driveItems: vi.fn(),
    githubRepos: vi.fn(),
  },
}))

const TOOLS: ToolRow[] = [
  { id: 't-1', name: 'Rank Engine', slug: 'rank-engine', summary: 'SEO analyzer' },
]

const SOURCES: SourceStatus[] = [
  {
    id: 's-1',
    tool_id: 't-1',
    tool_name: 'Rank Engine',
    kind: 'github_repo',
    locator: { repo: 'acme/rank-engine', branch: 'main' },
    status: 'active',
    status_detail: null,
    last_revision: 'abcdef123456',
    last_synced_at: '2026-12-24T10:00:00Z',
    has_index_document: false,
  },
]

function renderPage() {
  return render(
    <MemoryRouter initialEntries={['/admin/sync']}>
      <AdminSyncPage />
    </MemoryRouter>,
  )
}

describe('AdminSyncPage', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(api.adminSources).mockResolvedValue(SOURCES)
    vi.mocked(api.listTools).mockResolvedValue(TOOLS)
    vi.mocked(api.driveItems).mockResolvedValue([])
    vi.mocked(api.githubRepos).mockResolvedValue([])
  })

  it('renders sources table with locator and last revision', async () => {
    renderPage()
    expect(await screen.findByText('acme/rank-engine (main)')).toBeInTheDocument()
    expect(screen.getByText('Rank Engine')).toBeInTheDocument()
    expect(screen.getByText('abcdef12')).toBeInTheDocument()
    expect(screen.getByText(/Ask the owner to add 1stop.md/)).toBeInTheDocument()
  })

  it('names the tools that have no source yet', async () => {
    vi.mocked(api.listTools).mockResolvedValue([
      ...TOOLS,
      { id: 't-9', name: 'Empty Tool', slug: 'empty', summary: null },
    ])
    renderPage()
    expect(await screen.findByText(/Tools without a source: Empty Tool\./)).toBeInTheDocument()
  })

  it('allows creating a new tool via the Add Tool form', async () => {
    const newTool: ToolRow = { id: 't-2', name: 'Audit Bot', slug: 'audit-bot', summary: null }
    vi.mocked(api.createTool).mockResolvedValue(newTool)

    renderPage()
    await screen.findByText('acme/rank-engine (main)')

    fireEvent.click(screen.getByRole('button', { name: '+ Add Tool' }))
    fireEvent.change(screen.getByLabelText('Tool name'), { target: { value: 'Audit Bot' } })
    fireEvent.click(screen.getByRole('button', { name: 'Create Tool' }))

    await waitFor(() => {
      expect(api.createTool).toHaveBeenCalledWith({
        name: 'Audit Bot',
        slug: undefined,
        summary: undefined,
      })
    })
    expect(await screen.findByRole('status')).toHaveTextContent('Tool "Audit Bot" registered.')
  })

  it('allows adding a GitHub source and triggers single or full sync', async () => {
    const newSource: SourceStatus = {
      id: 's-2',
      tool_id: 't-1',
      tool_name: 'Rank Engine',
        kind: 'github_repo',
      locator: { repo: 'acme/docs', branch: 'main' },
      status: 'active',
      status_detail: null,
      last_revision: null,
      last_synced_at: null,
      has_index_document: false,
    }
    vi.mocked(api.createSource).mockResolvedValue(newSource)
    vi.mocked(api.syncSource).mockResolvedValue({ enqueued: 1, job_ids: ['j-1'] })
    vi.mocked(api.syncAll).mockResolvedValue({ enqueued: 2, job_ids: ['j-2', 'j-3'] })

    renderPage()
    await screen.findByText('acme/rank-engine (main)')

    fireEvent.click(screen.getByRole('button', { name: '+ Add Source' }))
    fireEvent.change(screen.getByLabelText('GitHub Repository'), { target: { value: 'acme/docs' } })
    fireEvent.click(screen.getByRole('button', { name: 'Add Source' }))

    await waitFor(() => {
      expect(api.createSource).toHaveBeenCalledWith({
        tool_id: 't-1',
        repo: 'acme/docs',
        branch: 'main',
      })
    })
    expect(await screen.findByText('acme/docs (main)')).toBeInTheDocument()

    const syncButtons = screen.getAllByRole('button', { name: 'Sync Now' })
    fireEvent.click(syncButtons[0])
    await waitFor(() => {
      expect(api.syncSource).toHaveBeenCalledWith('s-1')
    })
    expect(await screen.findByRole('status')).toHaveTextContent('Sync started.')

    fireEvent.click(screen.getByRole('button', { name: 'Sync All Active' }))
    await waitFor(() => {
      expect(api.syncAll).toHaveBeenCalledTimes(1)
    })
    expect(await screen.findByRole('status')).toHaveTextContent('Queued 2 sync jobs.')
  })

  it('adds a Google Drive folder', async () => {
    vi.mocked(api.createSource).mockResolvedValue({
      ...SOURCES[0],
      id: 's-3',
      kind: 'drive_file',
      locator: { folder_id: '1AbC_def-456' },
    })
    renderPage()
    await screen.findByText('acme/rank-engine (main)')

    fireEvent.click(screen.getByRole('button', { name: '+ Add Source' }))
    fireEvent.change(screen.getByLabelText('Documents are in'), { target: { value: 'drive' } })
    expect(screen.queryByLabelText('Branch')).not.toBeInTheDocument()
    const address = 'https://drive.google.com/drive/folders/1AbC_def-456'
    fireEvent.change(screen.getByLabelText('Drive folder address'), { target: { value: address } })
    fireEvent.click(screen.getByRole('button', { name: 'Add Source' }))

    await waitFor(() => {
      expect(api.createSource).toHaveBeenCalledWith({ tool_id: 't-1', drive_folder: address })
    })
    expect(await screen.findByText('folder_id: 1AbC_def-456')).toBeInTheDocument()
  })

  it('imports a CSV file and lists the rows it could not use', async () => {
    vi.mocked(api.importTools).mockResolvedValue({
      tools: 2,
      syncs_started: 1,
      issues: ['Row 3: missing tool name; skipped.'],
    })
    renderPage()
    await screen.findByText('acme/rank-engine (main)')

    const file = new File(['name\nA\nB\n'], 'tools.csv', { type: 'text/csv' })
    file.text = () => Promise.resolve('name\nA\nB\n')
    fireEvent.change(screen.getByLabelText('Import tools from a CSV file'), {
      target: { files: [file] },
    })

    expect(await screen.findByRole('status')).toHaveTextContent(
      'Imported 2 tools and started 1 sync.',
    )
    expect(api.importTools).toHaveBeenCalledWith('name\nA\nB\n')
    expect(screen.getByText('Row 3: missing tool name; skipped.')).toBeInTheDocument()
  })
})
