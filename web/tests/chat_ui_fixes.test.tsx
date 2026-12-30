import { StrictMode } from 'react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { AuthProvider } from '../src/hooks/useAuth'
import { MessageBubble } from '../src/components/MessageBubble'
import { ChatPage } from '../src/pages/ChatPage'
import * as client from '../src/api/client'
import * as sse from '../src/api/sse'
import { clearChats } from '../src/lib/chatStore'
import type { SSEEvent } from '../src/api/types'

const STAFF_USER = {
  id: 'u1',
  email: 'staff@rankuno.com',
  role: 'staff' as const,
  display_name: 'Staff',
}

describe('MessageBubble cap_reached messages', () => {
  it('shows distinct messages for day, month, and kill_switch scopes', () => {
    const { rerender } = render(
      <MessageBubble role="assistant" text="" capReached capScope="day" />,
    )
    expect(screen.getByText(/daily spend cap reached/i)).toBeInTheDocument()

    rerender(<MessageBubble role="assistant" text="" capReached capScope="month" />)
    expect(screen.getByText(/monthly spend cap reached/i)).toBeInTheDocument()

    rerender(<MessageBubble role="assistant" text="" capReached capScope="kill_switch" />)
    expect(screen.getByText(/temporarily paused by an admin/i)).toBeInTheDocument()
  })
})

describe('streamChat request payload', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
  })

  it('does not send model or max_tokens fields rejected by backend', async () => {
    const encoder = new TextEncoder()
    const stream = new ReadableStream({
      start(controller) {
        controller.enqueue(
          encoder.encode(
            'data: {"type":"done","conversation_id":"c1","message_id":"m1","input_tokens":1,"output_tokens":1,"cost_usd":0,"abstained":false,"cache_hit":false}\n\n',
          ),
        )
        controller.close()
      },
    })
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, body: stream })
    vi.stubGlobal('fetch', fetchMock)

    const received: SSEEvent[] = []
    for await (const ev of sse.streamChat('hi', {
      conversation_id: 'c1',
      scope_tool_id: 't1',
    })) {
      received.push(ev)
    }

    const body = JSON.parse(fetchMock.mock.calls[0][1].body as string) as Record<string, unknown>
    expect(body).toEqual({ message: 'hi', conversation_id: 'c1', scope_tool_id: 't1' })
    expect(body).not.toHaveProperty('model')
    expect(body).not.toHaveProperty('max_tokens')
    expect(received).toHaveLength(1)
  })
})

describe('ChatPage StrictMode, New Chat, and History', () => {
  beforeEach(() => {
    clearChats()
    vi.restoreAllMocks()
    Element.prototype.scrollIntoView = vi.fn()
    vi.spyOn(client.api, 'me').mockResolvedValue(STAFF_USER)
    vi.spyOn(client.api, 'listTools').mockResolvedValue([])
    vi.spyOn(client.api, 'listConversations').mockResolvedValue([
      {
        id: 'conv-old',
        channel: 'web',
        created_at: '2026-12-20T10:00:00Z',
        last_message_at: '2026-12-20T10:05:00Z',
      },
    ])
    vi.spyOn(client.api, 'getConversation').mockResolvedValue({
      id: 'conv-old',
      channel: 'web',
      created_at: '2026-12-20T10:00:00Z',
      last_message_at: '2026-12-20T10:05:00Z',
      messages: [
        {
          id: 'old-u',
          role: 'user',
          content: 'Old question',
          abstained: false,
          cache_hit: false,
          created_at: '2026-12-20T10:00:00Z',
          citations: [],
        },
        {
          id: 'old-a',
          role: 'assistant',
          content: 'Old answer',
          abstained: false,
          cache_hit: false,
          created_at: '2026-12-20T10:00:01Z',
          citations: [
            { label: 1, chunk_id: 'c1', tool: 'rae', title: 'Deploy guide', path: 'docs/deploy.md' },
          ],
        },
      ],
    })
  })

  it('appends the assistant reply only once under React StrictMode and resets on New chat', async () => {
    vi.spyOn(sse, 'streamChat').mockImplementation(async function* () {
      yield { type: 'token', text: 'Single reply', conversation_id: 'c1' }
      yield {
        type: 'done',
        conversation_id: 'c1',
        message_id: 'm1',
        input_tokens: 1,
        output_tokens: 2,
        cost_usd: 0,
        abstained: false,
        cache_hit: false,
      }
    })

    render(
      <StrictMode>
        <MemoryRouter initialEntries={['/chat']}>
          <AuthProvider>
            <ChatPage />
          </AuthProvider>
        </MemoryRouter>
      </StrictMode>,
    )

    const box = screen.getByPlaceholderText(/ask a question or describe a job/i)
    fireEvent.change(box, { target: { value: 'Hello' } })
    fireEvent.click(screen.getByRole('button', { name: 'Send' }))

    await waitFor(() => {
      expect(screen.getAllByText('Single reply')).toHaveLength(1)
    })

    fireEvent.click(screen.getByRole('button', { name: '+ New chat' }))
    await waitFor(() => {
      expect(screen.getByText(/ask about a rankuno tool, or say/i)).toBeInTheDocument()
    })
  })

  it('opens history sidebar and loads a previous conversation', async () => {
    render(
      <MemoryRouter initialEntries={['/chat']}>
        <AuthProvider>
          <ChatPage />
        </AuthProvider>
      </MemoryRouter>,
    )

    fireEvent.click(screen.getByRole('button', { name: 'History' }))
    const historyBtn = await screen.findByRole('button', { name: /20 dec|dec 20/i })
    fireEvent.click(historyBtn)

    await waitFor(() => {
      expect(screen.getByText('Old question')).toBeInTheDocument()
      expect(screen.getByText('Old answer')).toBeInTheDocument()
    })
    fireEvent.click(screen.getByRole('button', { name: /1 source/i }))
    expect(screen.getByText('Deploy guide')).toBeInTheDocument()
  })
})

describe('ChatPage tool filter', () => {
  it('says which tool was searched when nothing was found in it', async () => {
    clearChats()
    vi.restoreAllMocks()
    Element.prototype.scrollIntoView = vi.fn()
    vi.spyOn(client.api, 'me').mockResolvedValue(STAFF_USER)
    vi.spyOn(client.api, 'listTools').mockResolvedValue([
      { id: 't-a', name: 'Tool A', slug: 'tool-a', summary: null, has_documents: true },
      { id: 't-b', name: 'Empty Tool', slug: 'empty', summary: null, has_documents: false },
    ])
    vi.spyOn(client.api, 'listConversations').mockResolvedValue([])
    vi.spyOn(sse, 'streamChat').mockImplementation(async function* () {
      yield {
        type: 'done',
        conversation_id: 'c1',
        message_id: 'm1',
        input_tokens: 0,
        output_tokens: 0,
        cost_usd: 0,
        abstained: true,
        cache_hit: false,
      } satisfies SSEEvent
    })

    render(
      <MemoryRouter initialEntries={['/chat?tool=t-a']}>
        <AuthProvider>
          <ChatPage />
        </AuthProvider>
      </MemoryRouter>,
    )
    await screen.findByRole('option', { name: 'Tool A' })
    expect(screen.queryByRole('option', { name: 'Empty Tool' })).toBeNull()
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'What is Tool B?' } })
    fireEvent.click(screen.getByRole('button', { name: 'Send' }))

    expect(await screen.findByText(/Only Tool A was searched/)).toBeInTheDocument()
  })
})

describe('ChatPage failed question', () => {
  it('keeps the question on screen with a Try again button', async () => {
    clearChats()
    vi.restoreAllMocks()
    Element.prototype.scrollIntoView = vi.fn()
    vi.spyOn(client.api, 'me').mockResolvedValue(STAFF_USER)
    vi.spyOn(client.api, 'listTools').mockResolvedValue([])
    vi.spyOn(client.api, 'listConversations').mockResolvedValue([])
    const stream = vi.spyOn(sse, 'streamChat').mockImplementation(async function* () {
      yield { type: 'error', code: 'rate_limited', detail: 'Please wait.', conversation_id: '' }
    })
    render(
      <MemoryRouter initialEntries={['/chat']}>
        <AuthProvider>
          <ChatPage />
        </AuthProvider>
      </MemoryRouter>,
    )
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'My question' } })
    fireEvent.click(screen.getByRole('button', { name: 'Send' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Please wait.')
    expect(screen.getByText('My question')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
    await waitFor(() => expect(stream).toHaveBeenCalledTimes(2))
    expect(screen.getAllByText('My question')).toHaveLength(1)
  })
})
