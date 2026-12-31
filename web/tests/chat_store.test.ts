import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, renderHook, waitFor } from '@testing-library/react'
import { api } from '../src/api/client'
import * as sse from '../src/api/sse'
import type { ConversationDetail, SSEEvent } from '../src/api/types'
import {
  clearChats,
  loadConversations,
  newChat,
  openConversation,
  sendQuestion,
  tryAgain,
  useChatStore,
} from '../src/lib/chatStore'

const ANY = { id: null, name: null }

function done(id: string): SSEEvent {
  return {
    type: 'done',
    conversation_id: id,
    message_id: `answer-${id}`,
    input_tokens: 1,
    output_tokens: 1,
    cost_usd: 0,
    abstained: false,
    cache_hit: false,
  }
}

function summary(id: string) {
  return { id, channel: 'web', created_at: null, last_message_at: '2026-12-20T10:00:00Z' }
}

function detail(id: string, state: ConversationDetail['answer_state'], texts: string[]) {
  return {
    ...summary(id),
    answer_state: state,
    messages: texts.map((content, i) => ({
      id: `${id}-${i}`,
      role: i % 2 === 0 ? ('user' as const) : ('assistant' as const),
      content,
      abstained: false,
      cache_hit: false,
      created_at: null,
      citations: [],
    })),
  }
}

/** A stream that waits at every event until the test lets it go on. */
function heldStream(events: SSEEvent[], thenBreak = false) {
  const gates = events.map(() => {
    let release = () => {}
    const gate = new Promise<void>((resolve) => { release = resolve })
    return { gate, release }
  })
  const mock = vi.spyOn(sse, 'streamChat').mockImplementation(async function* () {
    for (const [i, event] of events.entries()) {
      await gates[i].gate
      yield event
    }
    if (thenBreak) throw new Error('connection lost')
  })
  return { mock, next: async (i: number) => act(async () => { gates[i].release() }) }
}

function store() {
  const { result } = renderHook(() => useChatStore())
  return {
    get state() { return result.current },
    get chat() {
      const { chats, currentKey } = result.current
      return currentKey === null ? undefined : chats[currentKey]
    },
    get ids() { return result.current.conversations?.map((c) => c.id) },
  }
}

const saved = (id: string): SSEEvent => ({ type: 'status', state: 'searching', conversation_id: id })
const token = (id: string, text: string): SSEEvent => ({ type: 'token', text, conversation_id: id })

describe('chat store', () => {
  beforeEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
    act(() => clearChats())
    vi.spyOn(api, 'listConversations').mockResolvedValue([summary('a'), summary('b')])
    vi.spyOn(api, 'getConversation').mockImplementation((id) =>
      Promise.resolve(detail(id, 'done', [`question ${id}`, `answer ${id}`])),
    )
  })

  it('loads the list and an opened chat only once', async () => {
    const s = store()
    await act(async () => { await Promise.all([loadConversations(), loadConversations()]) })
    await act(() => loadConversations())
    for (const id of ['a', 'b', 'a', 'b']) await act(() => openConversation(id))
    expect(api.listConversations).toHaveBeenCalledTimes(1)
    expect(api.getConversation).toHaveBeenCalledTimes(2)
    expect(s.chat?.messages[1].text).toBe('answer b')
  })

  it('adds a new chat to the copy and the top of the list as soon as its question is saved', async () => {
    const s = store()
    await act(() => loadConversations())
    const stream = heldStream([saved('new'), token('new', 'Hi'), done('new')])
    act(() => { void sendQuestion('Hello', ANY) })
    expect(s.chat?.messages.map((m) => m.text)).toEqual(['Hello'])
    expect(s.ids).toEqual(['a', 'b'])

    await stream.next(0)
    expect(s.ids).toEqual(['new', 'a', 'b'])
    expect(s.state.currentKey).toBe('new')

    await stream.next(1)
    await stream.next(2)
    expect(s.chat?.messages.map((m) => m.text)).toEqual(['Hello', 'Hi'])
    expect(s.chat?.pending).toBeNull()

    act(() => newChat())
    await act(() => openConversation('new'))
    expect(s.chat?.messages).toHaveLength(2)
    expect(api.getConversation).not.toHaveBeenCalled()
    expect(api.listConversations).toHaveBeenCalledTimes(1)
  })

  it('moves an old chat to the top when it gets a new question', async () => {
    const s = store()
    await act(() => loadConversations())
    await act(() => openConversation('b'))
    const stream = heldStream([saved('b'), token('b', 'More'), done('b')])
    act(() => { void sendQuestion('And?', ANY) })
    expect(s.ids).toEqual(['b', 'a'])
    for (const i of [0, 1, 2]) await stream.next(i)
    expect(s.chat?.messages.map((m) => m.text)).toEqual(['question b', 'answer b', 'And?', 'More'])
    expect(stream.mock).toHaveBeenCalledWith('And?', { conversation_id: 'b', scope_tool_id: null })
  })

  it('puts an answer in its own chat when the user has opened another one', async () => {
    const s = store()
    const stream = heldStream([saved('new'), token('new', 'Hi'), done('new')])
    act(() => { void sendQuestion('Hello', ANY) })
    await stream.next(0)
    await act(() => openConversation('a'))
    await stream.next(1)
    await stream.next(2)
    expect(s.state.currentKey).toBe('a')
    expect(s.chat?.messages).toHaveLength(2)
    expect(s.state.chats.new.messages.map((m) => m.text)).toEqual(['Hello', 'Hi'])
  })

  it('keeps the question after a failure and asks it again', async () => {
    const s = store()
    heldStream([]).mock.mockImplementation(async function* () {
      yield saved('new')
      yield { type: 'error', code: 'provider_busy', detail: 'Busy.', conversation_id: 'new' }
    })
    await act(() => sendQuestion('Hello', { id: 't', name: 'Tool' }))
    expect(s.chat?.failed).toBe('Busy.')
    expect(s.chat?.messages.map((m) => m.text)).toEqual(['Hello'])

    vi.mocked(api.getConversation).mockResolvedValue(detail('new', 'failed', ['Hello']))
    const again = vi.spyOn(sse, 'streamChat').mockImplementation(async function* () {
      yield token('new', 'Hi')
      yield done('new')
    })
    await act(() => tryAgain(ANY))
    expect(again).toHaveBeenLastCalledWith('Hello', { conversation_id: 'new', scope_tool_id: 't' })
    expect(s.chat?.messages.map((m) => m.text)).toEqual(['Hello', 'Hi'])
    expect(s.chat?.failed).toBeNull()
  })

  it('takes the saved answer when the connection is lost', async () => {
    const s = store()
    vi.mocked(api.getConversation).mockResolvedValue(detail('new', 'done', ['Hello', 'Full answer']))
    const stream = heldStream([saved('new'), token('new', 'Full')], true)
    act(() => { void sendQuestion('Hello', ANY) })
    await stream.next(0)
    await stream.next(1)
    await waitFor(() => expect(s.chat?.messages[1]?.text).toBe('Full answer'))
    expect(s.chat?.failed).toBeNull()
  })

  it('offers to try again when the server cannot be reached', async () => {
    const s = store()
    vi.spyOn(sse, 'streamChat').mockImplementation(async function* () {
      throw new Error('offline')
    })
    await act(() => sendQuestion('Hello', ANY))
    expect(s.chat?.failed).toBe('The connection was lost.')
    expect(s.chat?.pending).toBeNull()
  })

  it('shows an answer in progress and then the answer, after the user comes back', async () => {
    vi.useFakeTimers()
    const s = store()
    vi.mocked(api.getConversation).mockResolvedValueOnce(detail('a', 'in_progress', ['Q']))
    await act(() => openConversation('a'))
    expect(s.chat?.pending?.statusLabel).toBe('answer in progress…')
    await act(() => vi.advanceTimersByTimeAsync(3100))
    expect(s.chat?.pending).toBeNull()
    expect(s.chat?.messages[1].text).toBe('answer a')
  })

  it('shows a question that never got an answer as failed', async () => {
    const s = store()
    vi.mocked(api.getConversation).mockResolvedValue(detail('a', 'failed', ['Q']))
    await act(() => openConversation('a'))
    expect(s.chat?.failed).toMatch(/no answer/)
  })

  it('forgets everything at logout, also an answer that is still on its way', async () => {
    const s = store()
    await act(() => loadConversations())
    const stream = heldStream([saved('new'), token('new', 'Secret'), done('new')])
    act(() => { void sendQuestion('Hello', ANY) })
    await stream.next(0)
    act(() => clearChats())
    await stream.next(1)
    expect(s.state).toEqual({ conversations: null, listError: null, chats: {}, currentKey: null })
  })
})
