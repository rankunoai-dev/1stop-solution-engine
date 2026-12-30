import { useState, useRef, useEffect, type KeyboardEvent } from 'react'
import { useSearchParams } from 'react-router-dom'
import { NavBar } from '../components/NavBar'
import { MessageBubble } from '../components/MessageBubble'
import { SourcesPanel } from '../components/SourcesPanel'
import { api } from '../api/client'
import {
  loadConversations,
  newChat,
  openConversation,
  sendQuestion,
  tryAgain,
  useChatStore,
} from '../lib/chatStore'
import type { ToolRow } from '../api/types'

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

export function ChatPage() {
  const [searchParams] = useSearchParams()
  const { conversations, listError, chats, currentKey } = useChatStore()
  const chat = currentKey === null ? undefined : chats[currentKey]
  const messages = chat?.messages ?? []
  const pending = chat?.pending ?? null
  const failed = chat?.failed ?? null
  const sending = pending !== null
  const [input, setInput] = useState('')
  const [selectedToolId, setSelectedToolId] = useState<string | null>(
    searchParams.get('tool'),
  )
  const [tools, setTools] = useState<ToolRow[]>([])
  const [historyOpen, setHistoryOpen] = useState(false)
  const [openSources, setOpenSources] = useState<Set<string>>(new Set())
  const bottomRef = useRef<HTMLDivElement>(null)
  // A tool without documents gives no answers, so it is not offered.
  const searchable = tools.filter((t) => t.has_documents || t.id === selectedToolId)
  const scope = { id: selectedToolId, name: scopeName(tools, selectedToolId) }

  useEffect(() => {
    api.listTools().then(setTools).catch(() => { /* tools selector is optional */ })
    void loadConversations()
  }, [])

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [messages.length, pending, failed, currentKey])

  function handleNewChat() {
    newChat()
    setInput('')
  }

  async function handleSelectConversation(convId: string) {
    await openConversation(convId)
    setHistoryOpen(false)
  }

  function toggleSources(id: string) {
    setOpenSources((prev) => {
      const next = new Set(prev)
      if (!next.delete(id)) next.add(id)
      return next
    })
  }

  function sendMessage() {
    const text = input.trim()
    if (text.length === 0 || sending) return
    setInput('')
    void sendQuestion(text, scope)
  }

  function handleKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      sendMessage()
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
            onClick={() => {
              if (!historyOpen) void loadConversations() // again only if it failed before
              setHistoryOpen(!historyOpen)
            }}
          >
            {historyOpen ? 'Hide history' : 'History'}
          </button>
          <button
            type="button"
            className="btn btn--sm btn--secondary"
            onClick={handleNewChat}
          >
            + New chat
          </button>
          {searchable.length > 0 && (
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
                {searchable.map((t) => (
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
            {listError !== null && (
              <p className="form-error">{listError}</p>
            )}
            {conversations?.length === 0 && listError === null && (
              <p className="chat-history__empty">No past conversations yet.</p>
            )}
            {conversations !== null && conversations.length > 0 && (
              <ul className="chat-history__list">
                {conversations.map((c) => (
                  <li key={c.id}>
                    <button
                      type="button"
                      className={`chat-history__item${c.id === currentKey ? ' active' : ''}`}
                      onClick={() => { void handleSelectConversation(c.id) }}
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
            <div className="chat-empty">Ask about a RankUno tool, or say what you want to get done.</div>
          )}
          {messages.map((m) => (
            <div key={m.id} className="chat-message-group">
              <MessageBubble
                role={m.role}
                text={m.text}
                abstained={m.abstained}
                capReached={m.capReached}
                capScope={m.capScope}
                citations={m.citations}
                plan={m.plan}
                activity={m.activity}
              />
              {m.emptyScope !== null && (
                <p className="chat-scope-hint">
                  Only {m.emptyScope} was searched. To ask about another tool, choose it or
                  &ldquo;All tools&rdquo; in the filter above.
                </p>
              )}
              {m.role === 'assistant' && m.sources.length > 0 && (
                <SourcesPanel
                  items={m.sources}
                  open={openSources.has(m.id)}
                  onToggle={() => toggleSources(m.id)}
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
              plan={pending.plan}
              activity={pending.activity}
            />
          )}
          {failed !== null && pending === null && (
            <div className="chat-failed" role="alert">
              <span>{failed}</span>
              <button
                type="button"
                className="btn btn--sm btn--secondary"
                onClick={() => { void tryAgain(scope) }}
              >
                Try again
              </button>
            </div>
          )}
          <div ref={bottomRef} />
        </div>
        <div className="chat-input-bar">
          <textarea
            className="chat-textarea"
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={handleKeyDown}
            placeholder="Ask a question or describe a job… (Enter to send, Shift+Enter for a new line)"
            rows={1}
            disabled={sending}
          />
          <button
            type="button"
            className="btn btn--primary"
            onClick={sendMessage}
            disabled={sending || input.trim().length === 0}
          >
            {sending ? 'Sending…' : 'Send'}
          </button>
        </div>
      </div>
    </div>
  )
}
