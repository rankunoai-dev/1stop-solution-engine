import { useState, useRef, useEffect, useCallback, type KeyboardEvent } from 'react'
import { useSearchParams } from 'react-router-dom'
import { NavBar } from '../components/NavBar'
import { MessageBubble } from '../components/MessageBubble'
import { SourcesPanel } from '../components/SourcesPanel'
import { FeedbackBar } from '../components/FeedbackBar'
import { streamChat } from '../api/sse'
import { api } from '../api/client'
import type { SSEEvent, SourceItem, ToolRow } from '../api/types'

interface Citation {
  label: number
  chunk_id: string
  tool: string
  title: string
  path: string
  heading_path: string[]
  doc_date: string | null
}

interface Message {
  id: string
  role: 'user' | 'assistant'
  text: string
  isError: boolean
  abstained: boolean
  capReached: boolean
  sources: SourceItem[]
  citations: Citation[]
  messageId: string | null
  conversationId: string | null
  sourcesOpen: boolean
}

interface PendingState {
  text: string
  statusLabel: string
  conversationId: string | null
  sources: SourceItem[]
  citations: Citation[]
  abstained: boolean
  capReached: boolean
}

function makeUserMessage(text: string): Message {
  return {
    id: crypto.randomUUID(),
    role: 'user',
    text,
    isError: false,
    abstained: false,
    capReached: false,
    sources: [],
    citations: [],
    messageId: null,
    conversationId: null,
    sourcesOpen: false,
  }
}

export function ChatPage() {
  const [searchParams] = useSearchParams()
  const [messages, setMessages] = useState<Message[]>([])
  const [pending, setPending] = useState<PendingState | null>(null)
  const [input, setInput] = useState('')
  const [sending, setSending] = useState(false)
  const [currentConversationId, setCurrentConversationId] = useState<string | null>(null)
  const [selectedToolId, setSelectedToolId] = useState<string | null>(
    searchParams.get('tool'),
  )
  const [tools, setTools] = useState<ToolRow[]>([])
  const bottomRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    api.listTools().then(setTools).catch(() => { /* tools selector is optional */ })
  }, [])

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [messages, pending])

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
        setPending((p) =>
          p !== null
            ? { ...p, statusLabel: event.state, conversationId: event.conversation_id }
            : null,
        )
        break
      case 'sources':
        setPending((p) =>
          p !== null
            ? { ...p, sources: event.items, conversationId: event.conversation_id }
            : null,
        )
        break
      case 'citation':
        setPending((p) =>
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
                  },
                ],
                conversationId: event.conversation_id,
              }
            : null,
        )
        break
      case 'abstain':
        setPending((p) =>
          p !== null
            ? { ...p, abstained: true, conversationId: event.conversation_id }
            : null,
        )
        break
      case 'cap_reached':
        setPending((p) =>
          p !== null
            ? { ...p, capReached: true, conversationId: event.conversation_id }
            : null,
        )
        break
      case 'token':
        setPending((p) =>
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
      case 'done':
        setCurrentConversationId(event.conversation_id)
        setPending((p) => {
          if (p !== null) {
            setMessages((msgs) => [
              ...msgs,
              {
                id: crypto.randomUUID(),
                role: 'assistant',
                text: p.text,
                isError: false,
                abstained: p.abstained,
                capReached: p.capReached,
                sources: p.sources,
                citations: p.citations,
                messageId: event.message_id,
                conversationId: event.conversation_id,
                sourcesOpen: false,
              },
            ])
          }
          return null
        })
        break
      case 'error':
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
    setPending({
      text: '',
      statusLabel: 'connecting…',
      conversationId: currentConversationId,
      sources: [],
      citations: [],
      abstained: false,
      capReached: false,
    })

    try {
      for await (const event of streamChat(text, {
        conversation_id: currentConversationId,
        scope_tool_id: selectedToolId,
      })) {
        handleSSEEvent(event)
      }
    } catch {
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
    <div className="page-shell">
      <NavBar />
      <div className="chat-page">
        {tools.length > 0 && (
          <div className="chat-tool-bar">
            <label htmlFor="tool-select" className="chat-tool-bar__label">
              Filter by tool:
            </label>
            <select
              id="tool-select"
              className="form-select"
              value={selectedToolId ?? ''}
              onChange={(e) => setSelectedToolId(e.target.value || null)}
            >
              <option value="">All tools</option>
              {tools.map((t) => (
                <option key={t.id} value={t.id}>
                  {t.name}
                </option>
              ))}
            </select>
          </div>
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
              />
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
