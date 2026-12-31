import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { AuthProvider, useAuth } from '../src/hooks/useAuth'
import { AdminSpendPage } from '../src/pages/admin/AdminSpendPage'
import { AdminCardReviewPage } from '../src/pages/admin/AdminCardReviewPage'
import { AdminJobsPage } from '../src/pages/admin/AdminJobsPage'
import * as client from '../src/api/client'

const ADMIN_USER = {
  id: 'admin-1',
  email: 'admin@rankuno.com',
  role: 'admin' as const,
  display_name: 'Admin User',
  csrf_token: 'csrf-from-me',
}

function AuthConsumer() {
  const { user, loading, logout } = useAuth()
  if (loading) return <div>loading</div>
  return (
    <div>
      <span>{user ? user.email : 'anon'}</span>
      <button type="button" onClick={() => { void logout() }}>
        do-logout
      </button>
    </div>
  )
}

describe('AuthProvider CSRF restore & clear', () => {
  const originalLocation = window.location

  beforeEach(() => {
    vi.restoreAllMocks()
    client.clearCsrfToken()
  })

  afterEach(() => {
    Object.defineProperty(window, 'location', {
      configurable: true,
      value: originalLocation,
    })
  })

  it('restores csrf_token returned by /me on reload', async () => {
    vi.spyOn(client.api, 'me').mockResolvedValueOnce(ADMIN_USER)

    render(
      <MemoryRouter>
        <AuthProvider>
          <AuthConsumer />
        </AuthProvider>
      </MemoryRouter>,
    )

    await waitFor(() => {
      expect(screen.getByText('admin@rankuno.com')).toBeInTheDocument()
    })
    expect(client.getCsrfToken()).toBe('csrf-from-me')
  })

  it('handles /me response without csrf_token safely', async () => {
    vi.spyOn(client.api, 'me').mockResolvedValueOnce({
      id: 'u2',
      email: 'staff@rankuno.com',
      role: 'staff',
      display_name: null,
    })

    render(
      <MemoryRouter>
        <AuthProvider>
          <AuthConsumer />
        </AuthProvider>
      </MemoryRouter>,
    )

    await waitFor(() => {
      expect(screen.getByText('staff@rankuno.com')).toBeInTheDocument()
    })
    expect(client.getCsrfToken()).toBeNull()
  })

  it('clears csrf_token on logout', async () => {
    const setHref = vi.fn()
    Object.defineProperty(window, 'location', {
      configurable: true,
      value: {
        pathname: '/chat',
        get href() {
          return 'http://localhost/chat'
        },
        set href(val: string) {
          setHref(val)
        },
      },
    })
    vi.spyOn(client.api, 'me').mockResolvedValueOnce(ADMIN_USER)
    vi.spyOn(client.api, 'logout').mockResolvedValueOnce({})

    render(
      <MemoryRouter>
        <AuthProvider>
          <AuthConsumer />
        </AuthProvider>
      </MemoryRouter>,
    )

    await waitFor(() => {
      expect(client.getCsrfToken()).toBe('csrf-from-me')
    })

    fireEvent.click(screen.getByRole('button', { name: 'do-logout' }))

    await waitFor(() => {
      expect(client.getCsrfToken()).toBeNull()
      expect(setHref).toHaveBeenCalledWith('/login')
    })
  })
})

describe('AdminSpendPage guard contract', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    client.clearCsrfToken()
  })

  it('renders guard totals and toggles kill switch using guard.kill_switch', async () => {
    vi.spyOn(client.api, 'me').mockResolvedValue(ADMIN_USER)
    const spendSpy = vi
      .spyOn(client.api, 'adminSpend')
      .mockResolvedValueOnce({
        rows: [
          {
            day: '2026-12-23',
            purpose: 'answer',
            call_count: 5,
            input_tokens: 1000,
            output_tokens: 400,
            cost_usd: 1.25,
          },
        ],
        guard: {
          day_spent_usd: 1.25,
          month_spent_usd: 10.5,
          day_cap_usd: 5.0,
          month_cap_usd: 50.0,
          kill_switch: false,
        },
      })
      .mockResolvedValueOnce({
        rows: [],
        guard: {
          day_spent_usd: 1.25,
          month_spent_usd: 10.5,
          day_cap_usd: 5.0,
          month_cap_usd: 50.0,
          kill_switch: true,
        },
      })
    const killSpy = vi
      .spyOn(client.api, 'setKillSwitch')
      .mockResolvedValueOnce({ kill_switch: true })

    render(
      <MemoryRouter initialEntries={['/admin/spend']}>
        <AuthProvider>
          <AdminSpendPage />
        </AuthProvider>
      </MemoryRouter>,
    )

    await waitFor(() => {
      expect(screen.getByText('Day spent')).toBeInTheDocument()
    })
    expect(screen.getByText('cap: $5.0000')).toBeInTheDocument()
    expect(screen.getByText('$3.7500')).toBeInTheDocument()
    expect(screen.getByText('$10.5000')).toBeInTheDocument()
    expect(screen.getByText('cap: $50.0000')).toBeInTheDocument()
    expect(screen.getByText('$39.5000')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Enable' }))

    await waitFor(() => {
      expect(killSpy).toHaveBeenCalledWith(true)
      expect(spendSpy).toHaveBeenCalledTimes(2)
      expect(screen.getByText(/ENABLED/)).toBeInTheDocument()
    })
  })
})

describe('AdminCardReviewPage not-found handling', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    client.clearCsrfToken()
  })

  it('opens a blank draft form when backend returns "Card not found"', async () => {
    vi.spyOn(client.api, 'me').mockResolvedValue(ADMIN_USER)
    vi.spyOn(client.api, 'getCard').mockRejectedValueOnce(new client.ApiError(404, 'Card not found'))

    render(
      <MemoryRouter initialEntries={['/admin/cards/tool-1']}>
        <AuthProvider>
          <Routes>
            <Route path="/admin/cards/:toolId" element={<AdminCardReviewPage />} />
          </Routes>
        </AuthProvider>
      </MemoryRouter>,
    )

    await waitFor(() => {
      expect(screen.getByText('State: draft')).toBeInTheDocument()
    })
    expect(screen.getByRole('button', { name: 'Save draft' })).toBeInTheDocument()
    expect(screen.queryByText('Card not found')).not.toBeInTheDocument()
  })

  it('shows error for unrelated 404 like "Tool not found"', async () => {
    vi.spyOn(client.api, 'me').mockResolvedValue(ADMIN_USER)
    vi.spyOn(client.api, 'getCard').mockRejectedValueOnce(new client.ApiError(404, 'Tool not found'))

    render(
      <MemoryRouter initialEntries={['/admin/cards/missing']}>
        <AuthProvider>
          <Routes>
            <Route path="/admin/cards/:toolId" element={<AdminCardReviewPage />} />
          </Routes>
        </AuthProvider>
      </MemoryRouter>,
    )

    await waitFor(() => {
      expect(screen.getByText('Tool not found')).toBeInTheDocument()
    })
    expect(screen.queryByRole('button', { name: 'Save draft' })).not.toBeInTheDocument()
  })
})

describe('AdminJobsPage status filter contract', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    client.clearCsrfToken()
  })

  it('uses queued/succeeded filters matching the backend and handles null dates', async () => {
    vi.spyOn(client.api, 'me').mockResolvedValue(ADMIN_USER)
    const jobsSpy = vi.spyOn(client.api, 'adminJobs').mockResolvedValue([
      {
        id: 'j1',
        kind: 'ingestion.sync_source',
        status: 'queued',
        attempts: 0,
        max_attempts: 3,
        run_after: null,
        created_at: null,
        error: null,
      },
    ])

    render(
      <MemoryRouter initialEntries={['/admin/jobs']}>
        <AuthProvider>
          <AdminJobsPage />
        </AuthProvider>
      </MemoryRouter>,
    )

    await waitFor(() => {
      expect(screen.getByText('ingestion.sync_source')).toBeInTheDocument()
    })

    const select = screen.getByLabelText('Filter:')
    const options = Array.from(select.querySelectorAll('option')).map((o) => o.value)
    expect(options).toEqual(['', 'queued', 'running', 'succeeded', 'failed', 'dead'])

    fireEvent.change(select, { target: { value: 'queued' } })
    await waitFor(() => {
      expect(jobsSpy).toHaveBeenLastCalledWith('queued')
    })

    fireEvent.change(select, { target: { value: 'succeeded' } })
    await waitFor(() => {
      expect(jobsSpy).toHaveBeenLastCalledWith('succeeded')
    })
    expect(screen.getAllByText('—').length).toBeGreaterThanOrEqual(2)
  })
})

describe('AdminCardReviewPage submit and revise', () => {
  function renderCard(state: 'draft' | 'published') {
    vi.spyOn(client.api, 'me').mockResolvedValue(ADMIN_USER)
    vi.spyOn(client.api, 'getCard').mockResolvedValue({
      tool_id: 'tool-1', state, card: { problem: 'old' }, evidence: {}, drafted_model: null, version: 1,
    })
    render(
      <MemoryRouter initialEntries={['/admin/cards/tool-1']}>
        <AuthProvider>
          <Routes>
            <Route path="/admin/cards/:toolId" element={<AdminCardReviewPage />} />
          </Routes>
        </AuthProvider>
      </MemoryRouter>,
    )
  }

  beforeEach(() => {
    vi.restoreAllMocks()
    client.clearCsrfToken()
  })

  it('saves unsaved edits before submitting', async () => {
    renderCard('draft')
    const order: string[] = []
    const update = vi.spyOn(client.api, 'updateCard').mockImplementation(async () => {
      order.push('save')
      return { ok: 'updated' }
    })
    vi.spyOn(client.api, 'submitCard').mockImplementation(async () => {
      order.push('submit')
      return { ok: 'submitted' }
    })
    fireEvent.change(await screen.findByLabelText('Problem'), { target: { value: 'new' } })
    fireEvent.click(screen.getByRole('button', { name: 'Submit for review' }))
    expect(await screen.findByText('State: in_review')).toBeInTheDocument()
    expect(order).toEqual(['save', 'submit'])
    expect(update.mock.calls[0]?.[1]).toMatchObject({ problem: 'new' })
  })

  it('reopens a published card', async () => {
    renderCard('published')
    vi.spyOn(client.api, 'reviseCard').mockResolvedValue({ ok: 'draft' })
    fireEvent.click(await screen.findByRole('button', { name: 'Edit again' }))
    expect(await screen.findByText('State: draft')).toBeInTheDocument()
  })
})
