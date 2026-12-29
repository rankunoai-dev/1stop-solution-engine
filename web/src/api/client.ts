import type {
  UserInfo,
  UserRow,
  SpendResponse,
  JobRow,
  ToolRow,
  CardListItem,
  CardDetail,
  HandoverState,
  QuarantineItem,
  AuditRow,
  ConversationSummary,
  ConversationDetail,
  SourceStatus,
  RepoItem,
  DriveItem,
  SyncEnqueuedResponse,
  ImportToolsResponse,
} from './types'

const BASE = '/api/v1'

let csrfToken: string | null = null
export function setCsrfToken(t: string): void {
  csrfToken = t
}
export function clearCsrfToken(): void {
  csrfToken = null
}
export function getCsrfToken(): string | null {
  return csrfToken
}

export class ApiError extends Error {
  readonly status: number

  constructor(status: number, message: string) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

async function apiFetch<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    ...(init.headers as Record<string, string>),
  }
  if (csrfToken && init.method && init.method !== 'GET') {
    headers['X-CSRF-Token'] = csrfToken
  }
  const res = await fetch(BASE + path, { ...init, credentials: 'include', headers })
  if (res.status === 401) {
    // Avoid infinite full-page reload loops when probing /me or already on /login.
    // ProtectedRoute and AdminRoute handle SPA navigation when user is null.
    if (path !== '/me' && window.location.pathname !== '/login') {
      window.location.href = '/login'
    }
    throw new Error('Unauthenticated')
  }
  if (!res.ok) {
    const body = await res.json().catch(() => ({}))
    throw new ApiError(res.status, (body as { detail?: string }).detail ?? res.statusText)
  }
  return res.json() as Promise<T>
}

export const api = {
  requestCode: (email: string) =>
    apiFetch<Record<string, never>>('/auth/request-code', {
      method: 'POST',
      body: JSON.stringify({ email }),
    }),
  verifyCode: (email: string, code: string) =>
    apiFetch<{ csrf_token: string; user: UserInfo }>('/auth/verify-code', {
      method: 'POST',
      body: JSON.stringify({ email, code }),
    }),
  logout: () =>
    apiFetch<Record<string, never>>('/auth/logout', { method: 'POST' }),
  me: () => apiFetch<UserInfo>('/me'),
  // Tools
  listTools: () => apiFetch<ToolRow[]>('/tools'),
  // Conversations
  listConversations: () => apiFetch<ConversationSummary[]>('/conversations'),
  getConversation: (conversationId: string) =>
    apiFetch<ConversationDetail>(`/conversations/${conversationId}`),
  // Feedback
  submitFeedback: (conversationId: string, messageId: string, rating: -1 | 1, reason?: string) =>
    apiFetch<{ ok: boolean }>(`/conversations/${conversationId}/feedback`, {
      method: 'POST',
      body: JSON.stringify({ message_id: messageId, rating, reason }),
    }),
  // Admin
  adminUsers: () => apiFetch<UserRow[]>('/admin/users'),
  createUser: (data: { email: string; display_name?: string; role?: string }) =>
    apiFetch<UserRow>('/admin/users', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  patchUser: (
    id: string,
    data: Partial<{ is_active: boolean; role: string; display_name: string }>,
  ) =>
    apiFetch<UserRow>(`/admin/users/${id}`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),
  adminSpend: (days?: number) =>
    apiFetch<SpendResponse>(`/admin/spend${days !== undefined ? `?days=${days}` : ''}`),
  setKillSwitch: (enabled: boolean) =>
    apiFetch<{ kill_switch: boolean }>('/admin/spend/kill-switch', {
      method: 'POST',
      body: JSON.stringify({ enabled }),
    }),
  adminJobs: (status?: string) =>
    apiFetch<JobRow[]>(`/admin/jobs${status !== undefined ? `?status=${status}` : ''}`),
  retryJob: (id: string) =>
    apiFetch<JobRow>(`/admin/jobs/${id}/retry`, { method: 'POST', body: '{}' }),
  // Tools, sources and syncs
  adminSources: () => apiFetch<SourceStatus[]>('/admin/sync'),
  createTool: (data: { name: string; slug?: string; summary?: string }) =>
    apiFetch<ToolRow>('/admin/tools', { method: 'POST', body: JSON.stringify(data) }),
  importTools: (csv: string) =>
    apiFetch<ImportToolsResponse>('/admin/tools/import', {
      method: 'POST',
      body: JSON.stringify({ csv }),
    }),
  createSource: (data: { tool_id: string } & ({ repo: string; branch: string } | { drive_folder: string })) =>
    apiFetch<SourceStatus>('/admin/sources', { method: 'POST', body: JSON.stringify(data) }),
  githubRepos: () => apiFetch<RepoItem[]>('/admin/github/repos'),
  driveItems: () => apiFetch<DriveItem[]>('/admin/drive/items'),
  createSources: (data: {
    tool_id: string
    repos: { name: string; branch: string }[]
    drive: { id: string; name: string; kind: 'folder' | 'file' }[]
  }) =>
    apiFetch<{ added: number; already_added: number }>('/admin/sources/bulk', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  syncAll: () => apiFetch<SyncEnqueuedResponse>('/admin/sync', { method: 'POST', body: '{}' }),
  syncSource: (id: string) =>
    apiFetch<SyncEnqueuedResponse>(`/admin/sync/${id}`, { method: 'POST', body: '{}' }),
  // Catalog
  adminCards: () => apiFetch<CardListItem[]>('/admin/cards'),
  getCard: (toolId: string) => apiFetch<CardDetail>(`/admin/cards/${toolId}`),
  updateCard: (toolId: string, card: Record<string, unknown>, evidence: Record<string, unknown>) =>
    apiFetch<{ ok: string }>(`/admin/cards/${toolId}`, {
      method: 'PUT',
      body: JSON.stringify({ card, evidence }),
    }),
  submitCard: (toolId: string) =>
    apiFetch<{ ok: string }>(`/admin/cards/${toolId}/submit`, { method: 'POST', body: '{}' }),
  approveCard: (toolId: string) =>
    apiFetch<{ ok: string }>(`/admin/cards/${toolId}/approve`, { method: 'POST', body: '{}' }),
  reviseCard: (toolId: string) =>
    apiFetch<{ ok: string }>(`/admin/cards/${toolId}/revise`, { method: 'POST', body: '{}' }),
  getHandover: (toolId: string) => apiFetch<HandoverState>(`/admin/cards/${toolId}/handover`),
  saveHandoverAnswer: (toolId: string, questionKey: string, answer: string) =>
    apiFetch<{ ok: string; complete: boolean }>(`/admin/cards/${toolId}/handover`, {
      method: 'POST',
      body: JSON.stringify({ question_key: questionKey, answer }),
    }),
  // Quarantine
  listQuarantine: (unresolvedOnly = false) =>
    apiFetch<QuarantineItem[]>(`/admin/quarantine?unresolved_only=${unresolvedOnly}`),
  resolveQuarantine: (id: string, note: string) =>
    apiFetch<QuarantineItem>(`/admin/quarantine/${id}/resolve`, {
      method: 'POST',
      body: JSON.stringify({ note }),
    }),
  // Audit
  listAudit: (action?: string, actorUserId?: string, limit = 100) => {
    const params = new URLSearchParams()
    if (action) params.set('action', action)
    if (actorUserId) params.set('actor_user_id', actorUserId)
    params.set('limit', String(limit))
    return apiFetch<AuditRow[]>(`/admin/audit?${params}`)
  },
}
