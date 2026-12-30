/**
 * The chats of this browser tab, kept in memory until logout or until the page closes.
 *
 * An opened chat and the list of chats are loaded once.  After that this copy is updated
 * here, so opening a chat again needs no request.  It lives outside the page component, so
 * an answer goes on while the user is on another page or in another chat.
 */
import { useSyncExternalStore } from 'react'
import { api } from '../api/client'
import { streamChat } from '../api/sse'
import type {
  AgentActivity,
  CitationItem,
  ConversationDetail,
  ConversationSummary,
  Plan,
  SSEEvent,
  SourceItem,
} from '../api/types'

export interface Message {
  id: string
  role: 'user' | 'assistant'
  text: string
  abstained: boolean
  capReached: boolean
  capScope: string | null
  sources: SourceItem[]
  citations: CitationItem[]
  /** The only tool searched, when nothing was found in it. */
  emptyScope: string | null
  /** The agent's plan, and what it did to get there. */
  plan: Plan | null
  activity: AgentActivity[]
}

export interface Pending {
  text: string
  statusLabel: string
  sources: SourceItem[]
  citations: CitationItem[]
  abstained: boolean
  capReached: boolean
  capScope: string | null
  plan: Plan | null
  activity: AgentActivity[]
}

export interface Scope {
  id: string | null
  name: string | null
}

export interface Chat {
  /** null until the server has saved the first question. */
  id: string | null
  messages: Message[]
  /** The answer that is being written. */
  pending: Pending | null
  /** Why the last question has no answer; the user can try again. */
  failed: string | null
  /** The tool that the last question was about. */
  scope: Scope | null
}

interface State {
  conversations: ConversationSummary[] | null
  listError: string | null
  chats: Record<string, Chat>
  currentKey: string | null
}

const EMPTY: State = { conversations: null, listError: null, chats: {}, currentKey: null }
const NO_ANSWER = 'This question has no answer yet.'
const BROKEN = 'The connection was lost.'
const POLL_MS = 3000
const MAX_POLLS = 100 // five minutes

let state: State = EMPTY
let listRequest: Promise<void> | null = null
let openRequest = 0
// Goes up at logout, so that an answer still on its way cannot fill the copy again.
let session = 0
const listeners = new Set<() => void>()

function set(change: Partial<State>): void {
  state = { ...state, ...change }
  listeners.forEach((listener) => listener())
}

function setChat(key: string, change: Partial<Chat>): void {
  const chat = state.chats[key]
  if (chat !== undefined) set({ chats: { ...state.chats, [key]: { ...chat, ...change } } })
}

export function useChatStore(): State {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener)
      return () => listeners.delete(listener)
    },
    () => state,
  )
}

/** Forget everything; called at logout. */
export function clearChats(): void {
  session += 1
  listRequest = null
  set(EMPTY)
}

/** Load the list of chats once. */
export function loadConversations(): Promise<void> {
  if (state.conversations !== null) return Promise.resolve()
  if (listRequest !== null) return listRequest
  const started = session
  listRequest = api.listConversations().then(
    (list) => {
      if (started !== session) return
      listRequest = null
      // A chat can have started while the list was loading.
      const own = state.conversations ?? []
      const known = new Set(own.map((c) => c.id))
      set({ conversations: [...own, ...list.filter((c) => !known.has(c.id))], listError: null })
    },
    () => {
      if (started !== session) return
      listRequest = null
      set({ listError: 'Failed to load history.' })
    },
  )
  return listRequest
}

/** Put a chat at the top of the list, and add it if it is new. */
function moveToTop(id: string): void {
  const now = new Date().toISOString()
  const list = state.conversations ?? []
  const entry = list.find((c) => c.id === id) ?? { id, channel: 'web', created_at: now }
  const top = { ...entry, last_message_at: now }
  const rest = list.filter((c) => c.id !== id)
  if (state.conversations === null && listRequest === null) return // it will be in the list
  set({ conversations: [top, ...rest] })
}

export function newChat(): void {
  openRequest += 1
  set({ currentKey: null })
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

function fromServer(detail: ConversationDetail): Partial<Chat> & { messages: Message[] } {
  return {
    id: detail.id,
    messages: detail.messages.map((m) => ({
      id: m.id,
      role: m.role,
      text: m.content ?? '',
      abstained: m.abstained,
      capReached: false,
      capScope: null,
      sources: sourcesFromCitations(m.citations ?? []),
      citations: m.citations ?? [],
      emptyScope: null,
      plan: m.plan ?? null,
      activity: m.activity ?? [],
    })),
    pending: detail.answer_state === 'in_progress' ? newPending('answer in progress…') : null,
    failed: detail.answer_state === 'failed' ? NO_ANSWER : null,
  }
}

/** Show a chat; only the first time it is loaded from the server. */
export async function openConversation(id: string): Promise<void> {
  const request = ++openRequest
  if (state.chats[id] !== undefined) {
    set({ currentKey: id, listError: null })
    return
  }
  const started = session
  try {
    const chat = fromServer(await api.getConversation(id))
    if (started !== session) return
    if (state.chats[id] === undefined) {
      set({
        chats: {
          ...state.chats,
          [id]: { id, pending: null, failed: null, scope: null, ...chat },
        },
      })
      if (chat.pending) void waitForAnswer(id)
    }
    // Not when the user has picked another chat in the meantime.
    if (request === openRequest) set({ currentKey: id, listError: null })
  } catch {
    if (started === session) set({ listError: 'Failed to open conversation.' })
  }
}

/** Ask the server until an answer that is written without us is ready. */
async function waitForAnswer(id: string): Promise<void> {
  const started = session
  for (let i = 0; i < MAX_POLLS; i += 1) {
    await new Promise((resolve) => setTimeout(resolve, POLL_MS))
    if (started !== session) return
    const detail = await api.getConversation(id).catch(() => null)
    if (started !== session) return
    if (detail !== null && detail.answer_state !== 'in_progress') {
      setChat(id, fromServer(detail))
      return
    }
  }
  setChat(id, { pending: null, failed: NO_ANSWER })
}

function newPending(statusLabel: string): Pending {
  return {
    text: '',
    statusLabel,
    sources: [],
    citations: [],
    abstained: false,
    capReached: false,
    capScope: null,
    plan: null,
    activity: [],
  }
}

/** Ask a question in the chat that is open, or in a new one. */
export async function sendQuestion(text: string, scope: Scope): Promise<void> {
  const key = state.currentKey ?? `new-${crypto.randomUUID()}`
  const chat = state.chats[key] ?? {
    id: null,
    messages: [],
    pending: null,
    failed: null,
    scope: null,
  }
  if (chat.pending !== null) return
  const question: Message = {
    id: crypto.randomUUID(),
    role: 'user',
    text,
    abstained: false,
    capReached: false,
    capScope: null,
    sources: [],
    citations: [],
    emptyScope: null,
    plan: null,
    activity: [],
  }
  openRequest += 1
  set({
    currentKey: key,
    chats: { ...state.chats, [key]: { ...chat, messages: [...chat.messages, question] } },
  })
  await ask(key, text, scope)
}

/** Ask the last question of the open chat again. */
export async function tryAgain(fallback: Scope): Promise<void> {
  const key = state.currentKey
  const chat = key === null ? undefined : state.chats[key]
  const question = chat?.messages[chat.messages.length - 1]
  if (key === null || chat === undefined || question?.role !== 'user' || chat.pending) return
  if (chat.id !== null) {
    // The answer can have arrived after the connection was lost.
    setChat(key, { pending: newPending('connecting…'), failed: null })
    if (await catchUp(key, chat.id)) return
  }
  await ask(key, question.text, chat.scope ?? fallback)
}

/** Take the chat from the server; return false if its last question has no answer. */
async function catchUp(key: string, id: string): Promise<boolean> {
  const started = session
  const detail = await api.getConversation(id).catch(() => null)
  if (started !== session) return true
  if (detail === null || detail.answer_state === 'failed') return false
  setChat(key, fromServer(detail))
  if (detail.answer_state === 'in_progress') void waitForAnswer(key)
  return true
}

async function ask(startKey: string, text: string, scope: Scope): Promise<void> {
  const started = session
  let key = startKey
  let finished = false
  setChat(key, { pending: newPending('connecting…'), failed: null, scope })

  try {
    const options = { conversation_id: state.chats[key]?.id ?? null, scope_tool_id: scope.id }
    if (options.conversation_id !== null) moveToTop(options.conversation_id)
    for await (const event of streamChat(text, options)) {
      if (started !== session) return
      const id = event.conversation_id
      const chat = state.chats[key]
      if (id && chat !== undefined && chat.id !== id) {
        // The question is saved now: the new chat gets its real id and a place in the list.
        const { [key]: _old, ...others } = state.chats
        set({
          chats: { ...others, [id]: { ...chat, id } },
          currentKey: state.currentKey === key ? id : state.currentKey,
        })
        key = id
        moveToTop(id)
      }
      handleEvent(key, event)
      if (event.type === 'done' || event.type === 'error') finished = true
    }
  } catch {
    // Handled below, together with a stream that stopped half way.
  }
  if (finished || started !== session) return
  const id = state.chats[key]?.id ?? null
  if (id !== null && (await catchUp(key, id))) return
  if (started === session) setChat(key, { pending: null, failed: BROKEN })
}

function handleEvent(key: string, event: SSEEvent): void {
  const chat = state.chats[key]
  const pending = chat?.pending
  if (chat === undefined || !pending) return
  const update = (change: Partial<Pending>) => setChat(key, { pending: { ...pending, ...change } })
  switch (event.type) {
    case 'status':
      update({ statusLabel: event.state })
      break
    case 'step':
      update({ activity: [...pending.activity, { kind: event.kind, text: event.text }] })
      break
    case 'plan':
      update({ plan: event.plan })
      break
    case 'sources':
      update({ sources: event.items })
      break
    case 'citation': {
      const { type: _type, conversation_id: _id, ...citation } = event
      update({ citations: [...pending.citations, citation] })
      break
    }
    case 'abstain':
      update({ abstained: true })
      break
    case 'cap_reached':
      update({ capReached: true, capScope: event.scope })
      break
    case 'token':
      update({ text: pending.text + event.text, statusLabel: 'answering…' })
      break
    case 'done': {
      const answer: Message = {
        id: event.message_id || crypto.randomUUID(),
        role: 'assistant',
        text: pending.text,
        abstained: pending.abstained,
        capReached: pending.capReached,
        capScope: pending.capScope,
        sources: pending.sources,
        citations: pending.citations,
        emptyScope: event.abstained ? (chat.scope?.name ?? null) : null,
        plan: pending.plan,
        activity: pending.activity,
      }
      setChat(key, { messages: [...chat.messages, answer], pending: null })
      if (chat.id !== null) moveToTop(chat.id)
      break
    }
    case 'error':
      setChat(key, { pending: null, failed: event.detail })
      break
  }
}
