// Auth
export interface UserInfo {
  id: string
  email: string
  role: 'staff' | 'admin'
  display_name: string | null
  csrf_token?: string
}
export interface VerifyCodeResponse {
  csrf_token: string
  user: UserInfo
}

// Tools
export interface ToolRow {
  id: string
  name: string
  slug: string
  summary: string | null
  /** False when the chat has nothing to search for this tool; left out for a new tool. */
  has_documents?: boolean
}

// Admin — sources and syncs
export interface SourceStatus {
  id: string
  tool_id: string | null
  tool_name: string | null
  kind: string
  locator: Record<string, unknown>
  status: string
  status_detail: string | null
  last_revision: string | null
  last_synced_at: string | null
  has_index_document: boolean
}
export interface RepoItem {
  name: string
  branch: string
  private: boolean
}
export interface DriveItem {
  id: string
  name: string
  kind: 'folder' | 'file'
  /** The shared folder it is in; empty for a file that is shared on its own. */
  folder: string
  readable: boolean
}
export interface SyncEnqueuedResponse {
  enqueued: number
  job_ids: string[]
}
export interface ImportToolsResponse {
  tools: number
  syncs_started: number
  issues: string[]
}

// Chat — source item inside a SourcesEvent
export interface SourceItem {
  label: number
  tool: string
  title: string
  path: string
  doc_date: string | null
  url?: string | null
}

// Chat — citation item from SSE citation event or stored conversation
export interface CitationItem {
  label: number
  chunk_id: string
  tool?: string
  title?: string
  path?: string
  heading_path?: string[]
  doc_date?: string | null
  url?: string | null
}

// Chat — conversation history
export interface ConversationSummary {
  id: string
  channel: string
  created_at: string | null
  last_message_at: string | null
}

export interface ConversationMessage {
  id: string
  role: 'user' | 'assistant'
  content: string | null
  abstained: boolean
  cache_hit: boolean
  created_at: string | null
  citations: CitationItem[]
  plan?: Plan | null
  activity?: AgentActivity[]
}

export interface ConversationDetail {
  id: string
  channel: string
  created_at: string | null
  last_message_at: string | null
  /** For the last question: answered, being answered now, or it failed. */
  answer_state?: 'done' | 'in_progress' | 'failed'
  messages: ConversationMessage[]
}

// Chat SSE events
export type SSEEvent =
  | { type: 'status'; state: string; conversation_id: string }
  | { type: 'step'; kind: string; text: string; conversation_id: string }
  | { type: 'plan'; plan: Plan; conversation_id: string }
  | { type: 'sources'; items: SourceItem[]; conversation_id: string }
  | {
      type: 'citation'
      label: number
      chunk_id: string
      tool: string
      title: string
      path: string
      heading_path: string[]
      doc_date: string | null
      url?: string | null
      conversation_id: string
    }
  | { type: 'abstain'; reason: string; conversation_id: string }
  | { type: 'cap_reached'; scope: string; conversation_id: string }
  | { type: 'token'; text: string; conversation_id: string }
  | {
      type: 'done'
      conversation_id: string
      message_id: string
      input_tokens: number
      output_tokens: number
      cost_usd: number
      abstained: boolean
      cache_hit: boolean
    }
  | { type: 'error'; code: string; detail: string; conversation_id: string }

// Admin
export interface UserRow {
  id: string
  email: string
  display_name: string | null
  role: string
  is_active: boolean
  created_at: string
  last_login_at: string | null
  active_sessions: number
  llm_call_count: number
  total_input_tokens: number
  total_output_tokens: number
  total_cost_usd: number
}
export interface SpendRow {
  day: string
  purpose: string
  call_count: number
  input_tokens: number
  output_tokens: number
  cost_usd: number
}
export interface SpendResponse {
  rows: SpendRow[]
  guard: {
    day_spent_usd: number
    month_spent_usd: number
    day_cap_usd: number
    month_cap_usd: number
    kill_switch: boolean
  }
}
// Catalog — tool cards
export interface ToolCardFields {
  problem: string
  inputs: string
  outputs: string
  link: string
  how_to_run: string
  stack: string
  entry_points: string[]
  capabilities: string[]
  guardrails: string[]
  limitations: string[]
}
/** The card as every user can read it; card is null until an admin publishes it. */
export interface PublicToolCard {
  tool_id: string
  status: string
  author: string | null
  maintainer: string | null
  state: string
  card: ToolCardFields | null
}

export interface CardListItem {
  tool_id: string
  name: string
  slug: string
  state: string
}
export interface CardDetail {
  tool_id: string
  state: string
  card: Record<string, unknown>
  evidence: Record<string, unknown>
  drafted_model: string | null
  version: number
}
export interface HandoverQuestion {
  key: string
  question: string
  answer: string | null
}
export interface HandoverState {
  tool_id: string
  complete: boolean
  questions: HandoverQuestion[]
}

export interface JobRow {
  id: string
  kind: string
  status: string
  attempts: number
  max_attempts: number
  run_after: string | null
  created_at: string | null
  error: string | null
}

// Quarantine
export interface QuarantineItem {
  id: string
  path: string
  rule: string
  line_number: number | null
  resolved_at: string | null
  resolved_by: string | null
  resolution_note: string | null
  created_at: string | null
  source_locator: string | null
  tool_name: string | null
  tool_slug: string | null
}

// Audit log
export interface AuditRow {
  id: number
  at: string | null
  actor_user_id: string | null
  actor_email: string | null
  actor_name: string | null
  action: string
  target: string
  detail: Record<string, unknown>
}

// Chat agent: the plan it ends with, and what it did on the way
export interface PlanStep {
  kind: 'tool' | 'prompt' | 'by_hand'
  title: string
  tool: string
  do: string
  evidence: string
  attach: string
  prompt: string
  result: string
  tool_id: string | null
  link: string | null
  contact: string | null
}
export interface OpenPart {
  need: string
  why: string
  tool: string
  request: string
  contact: string | null
}
export interface Plan {
  goal: string
  steps: PlanStep[]
  open: OpenPart[]
  uses_tools: boolean
}
export interface AgentActivity {
  kind: string
  text: string
}
