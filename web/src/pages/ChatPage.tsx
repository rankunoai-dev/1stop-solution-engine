import { useState, useRef, useEffect, useCallback, type KeyboardEvent } from 'react'
import { useSearchParams } from 'react-router-dom'
import { NavBar } from '../components/NavBar'
import { MessageBubble } from '../components/MessageBubble'
import { SourcesPanel } from '../components/SourcesPanel'
import { FeedbackBar } from '../components/FeedbackBar'
import { streamChat } from '../api/sse'
import { api } from '../api/client'
import type {
  CitationItem,
  ConversationSummary,
  SSEEvent,
  SourceItem,
  ToolRow,
} from '../api/types'

interface Message {
  id: string
  role: 'user' | 'assistant'
  text: string
  isError: boolean
  abstained: boolean
  capReached: boolean
  capScope: string | null
  sources: SourceItem[]
  citations: CitationItem[]
  messageId: string | null
  conversationId: string | null
  sourcesOpen: boolean
  /** The only tool searched, when nothing was found in it. */
  emptyScope?: string | null
}

interface PendingState {
  text: string
  statusLabel: string
  conversationId: string | null
  sources: SourceItem[]
  citations: CitationItem[]
  abstained: boolean
  capReached: boolean
  capScope: string | null
}

function makeUserMessage(text: string): Message {
  return {
    id: crypto.randomUUID(),
    role: 'user',
    text,
    isError: false,
    abstained: false,
    capReached: false,
    capScope: null,
    sources: [],
    citations: [],
    messageId: null,
    conversationId: null,
    sourcesOpen: false,
  }
}

function scopeName(tools: ToolRow[], toolId: string | null): string | null {
  if (toolId === null) return null
  return tools.find((t) => t.id === toolId)?.name ?? 'the selected tool'
}

function fmtConversationDate(iso: string | null): string {
  if (!iso) return 'Conversation'
  return new Date(iso).toLocaleString(undefined, {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  })
}

// Stored messages keep their citations but not the full source list.
function sourcesFromCitations(citations: CitationItem[]): SourceItem[] {
  return citations.map((c) => ({
    label: c.label,
    tool: c.tool ?? '',
    title: c.title ?? c.path ?? 'Source',
    path: c.path ?? '',
    doc_date: c.doc_date ?? null,
    url: c.url ?? null,
  }))
}

export function ChatPage() {
  const [searchParams] = useSearchParams()
  const [messages, setMessages] = useState<Message[]>([])
  const [pending, setPending] = useState<PendingState | null>(null)
  const pendingRef = useRef<PendingState | null>(null)
  const [input, setInput] = useState('')
  const [sending, setSending] = useState(false)
  const [currentConversationId, setCurrentConversationId] = useState<string | null>(null)
  const [selectedToolId, setSelectedToolId] = useState<string | null>(
    searchParams.get('tool'),
  )
  const [tools, setTools] = useState<ToolRow[]>([])
  const [historyOpen, setHistoryOpen] = useState(false)
  const [conversations, setConversations] = useState<ConversationSummary[]>([])
  const [historyError, setHistoryError] = useState<string | null>(null)
  const bottomRef = useRef<HTMLDivElement>(null)

  const updatePending = useCallback(
    (updater: (prev: PendingState | null) => PendingState | null) => {
      const next = updater(pendingRef.current)
      pendingRef.current = next
      setPending(next)
    },
    [],
  )

  const refreshHistory = useCallback(() => {
    api
      .listConversations()
      .then((list) => {
        setConversations(list)
        setHistoryError(null)
      })
      .catch(() => {
        setHistoryError('Failed to load history.')
      })
  }, [])

  useEffect(() => {
    api.listTools().then(setTools).catch(() => { /* tools selector is optional */ })
    refreshHistory()
  }, [refreshHistory])

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [messages, pending])

  function handleNewChat() {
    if (sending) return
    pendingRef.current = null
    setPending(null)
    setMessages([])
    setCurrentConversationId(null)
    setInput('')
  }

  async function handleSelectConversation(convId: string) {
    if (sending) return
    try {
      const detail = await api.getConversation(convId)
      pendingRef.current = null
      setPending(null)
      setCurrentConversationId(detail.id)
      setMessages(
        detail.messages.map((m) => ({
          id: m.id,
          role: m.role,
          text: m.content ?? '',
          isError: false,
          abstained: m.abstained,
          capReached: false,
          capScope: null,
          sources: sourcesFromCitations(m.citations ?? []),
          citations: m.citations ?? [],
          messageId: m.role === 'assistant' ? m.id : null,
          conversationId: detail.id,
          sourcesOpen: false,
        })),
      )
      setHistoryOpen(false)
    } catch {
      setHistoryError('Failed to open conversation.')
    }
  }

  function handleKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      if (!sending && input.trim().length > 0) {
        void sendMessage()
      }
    }
  }

  const toggleSources = useCallback((msgId: string) => {
    setMessages((prev) =>
      prev.map((m) => (m.id === msgId ? { ...m, sourcesOpen: !m.sourcesOpen } : m)),
    )
  }, [])

  function handleSSEEvent(event: SSEEvent) {
    switch (event.type) {
      case 'status':
        updatePending((p) =>
          p !== null
            ? { ...p, statusLabel: event.state, conversationId: event.conversation_id }
            : null,
        )
        break
      case 'sources':
        updatePending((p) =>
          p !== null
            ? { ...p, sources: event.items, conversationId: event.conversation_id }
            : null,
        )
        break
      case 'citation':
        updatePending((p) =>
          p !== null
            ? {
                ...p,
                citations: [
                  ...p.citations,
                  {
                    label: event.label,
                    chunk_id: event.chunk_id,
                    tool: event.tool,
                    title: event.title,
                    path: event.path,
                    heading_path: event.heading_path,
                    doc_date: event.doc_date,
                    url: event.url,
                  },
                ],
                conversationId: event.conversation_id,
              }
            : null,
        )
        break
      case 'abstain':
        updatePending((p) =>
          p !== null
            ? { ...p, abstained: true, conversationId: event.conversation_id }
            : null,
        )
        break
      case 'cap_reached':
        updatePending((p) =>
          p !== null
            ? {
                ...p,
                capReached: true,
                capScope: event.scope,
                conversationId: event.conversation_id,
              }
            : null,
        )
        break
      case 'token':
        updatePending((p) =>
          p !== null
            ? {
                ...p,
                text: p.text + event.text,
                statusLabel: 'answering…',
                conversationId: event.conversation_id,
              }
            : null,
        )
        break
      case 'done': {
        // Read snapshot from ref and update pending & messages as sibling state
        // updates so React StrictMode never appends the assistant reply twice.
        const finished = pendingRef.current
        pendingRef.current = null
        setPending(null)
        setCurrentConversationId(event.conversation_id)
        if (finished !== null) {
          setMessages((msgs) => [
            ...msgs,
            {
              id: crypto.randomUUID(),
              role: 'assistant',
              text: finished.text,
              isError: false,
              abstained: finished.abstained,
              capReached: finished.capReached,
              capScope: finished.capScope,
              sources: finished.sources,
              citations: finished.citations,
              messageId: event.message_id || null,
              conversationId: event.conversation_id,
              sourcesOpen: false,
              emptyScope: event.abstained ? scopeName(tools, selectedToolId) : null,
            },
          ])
        }
        refreshHistory()
        break
      }
      case 'error':
        pendingRef.current = null
        setPending(null)
        setMessages((prev) => [
          ...prev,
          {
            id: crypto.randomUUID(),
            role: 'assistant',
            text: `Error: ${event.detail}`,
            isError: true,
            abstained: false,
            capReached: false,
            capScope: null,
            sources: [],
            citations: [],
            messageId: null,
            conversationId: event.conversation_id,
            sourcesOpen: false,
          },
        ])
        break
    }
  }

  async function sendMessage() {
    const text = input.trim()
    if (text.length === 0 || sending) return
    setInput('')
    setSending(true)

    setMessages((prev) => [...prev, makeUserMessage(text)])
    const initialPending: PendingState = {
      text: '',
      statusLabel: 'connecting…',
      conversationId: currentConversationId,
      sources: [],
      citations: [],
      abstained: false,
      capReached: false,
      capScope: null,
    }
    pendingRef.current = initialPending
    setPending(initialPending)

    try {
      for await (const event of streamChat(text, {
        conversation_id: currentConversationId,
        scope_tool_id: selectedToolId,
      })) {
        handleSSEEvent(event)
      }
    } catch {
      pendingRef.current = null
      setPending(null)
      setMessages((prev) => [
        ...prev,
        {
          id: crypto.randomUUID(),
          role: 'assistant',
          text: 'Connection error. Please try again.',
          isError: true,
          abstained: false,
          capReached: false,
          capScope: null,
          sources: [],
          citations: [],
          messageId: null,
          conversationId: null,
          sourcesOpen: false,
        },
      ])
    } finally {
      setSending(false)
    }
  }

  return (
    <div className="page-shell page-shell--fixed">
      <NavBar />
      <div className="chat-page">
        <div className="chat-tool-bar">
          <button
            type="button"
            className="btn btn--sm btn--secondary"
            onClick={() => setHistoryOpen((o) => !o)}
          >
            {historyOpen ? 'Hide history' : 'History'}
          </button>
          <button
            type="button"
            className="btn btn--sm btn--secondary"
            onClick={handleNewChat}
            disabled={sending}
          >
            + New chat
          </button>
          {tools.length > 0 && (
            <>
              <label htmlFor="tool-select" className="chat-tool-bar__label">
                Filter by tool:
              </label>
              <select
                id="tool-select"
                className="form-select"
                value={selectedToolId ?? ''}
                disabled={sending}
                onChange={(e) => setSelectedToolId(e.target.value || null)}
              >
                <option value="">All tools</option>
                {tools.map((t) => (
                  <option key={t.id} value={t.id}>
                    {t.name}
                  </option>
                ))}
              </select>
            </>
          )}
        </div>
        {historyOpen && (
          <aside className="chat-history" aria-label="Conversation history">
            {historyError !== null && (
              <p className="form-error">{historyError}</p>
            )}
            {conversations.length === 0 && historyError === null && (
              <p className="chat-history__empty">No past conversations yet.</p>
            )}
            {conversations.length > 0 && (
              <ul className="chat-history__list">
                {conversations.map((c) => (
                  <li key={c.id}>
                    <button
                      type="button"
                      className={`chat-history__item${c.id === currentConversationId ? ' active' : ''}`}
                      onClick={() => { void handleSelectConversation(c.id) }}
                      disabled={sending}
                    >
                      {fmtConversationDate(c.last_message_at ?? c.created_at)}
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </aside>
        )}
        <div className="chat-messages">
          {messages.length === 0 && pending === null && (
            <div className="chat-empty">Ask anything about RankUno tools.</div>
          )}
          {messages.map((m) => (
            <div key={m.id} className="chat-message-group">
              <MessageBubble
                role={m.role}
                text={m.text}
                isError={m.isError}
                abstained={m.abstained}
                capReached={m.capReached}
                capScope={m.capScope}
                citations={m.citations}
              />
              {m.emptyScope != null && (
                <p className="chat-scope-hint">
                  Only {m.emptyScope} was searched. To ask about another tool, choose it or
                  &ldquo;All tools&rdquo; in the filter above.
                </p>
              )}
              {m.role === 'assistant' && m.sources.length > 0 && (
                <SourcesPanel
                  items={m.sources}
                  open={m.sourcesOpen}
                  onToggle={() => toggleSources(m.id)}
                />
              )}
              {m.role === 'assistant' &&
                m.messageId !== null &&
                m.conversationId !== null && (
                  <FeedbackBar
                    messageId={m.messageId}
                    conversationId={m.conversationId}
                  />
                )}
            </div>
          ))}
          {pending !== null && (
            <MessageBubble
              role="assistant"
              text={pending.text}
              pending
              statusLabel={pending.statusLabel}
              abstained={pending.abstained}
              capReached={pending.capReached}
              capScope={pending.capScope}
              citations={pending.citations}
            />
          )}
          <div ref={bottomRef} />
        </div>
        <div className="chat-input-bar">
          <textarea
            className="chat-textarea"
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={handleKeyDown}
            placeholder="Ask about a RankUno tool… (Enter to send, Shift+Enter for newline)"
            rows={1}
            disabled={sending}
          />
          <button
            type="button"
            className="btn btn--primary"
            onClick={() => {
              void sendMessage()
            }}
            disabled={sending || input.trim().length === 0}
          >
            {sending ? 'Sending…' : 'Send'}
          </button>
        </div>
      </div>
    </div>
  )
}
