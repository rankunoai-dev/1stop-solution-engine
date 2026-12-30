import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { AuthProvider } from '../src/hooks/useAuth'
import { ChatPage } from '../src/pages/ChatPage'
import { PlanCard } from '../src/components/PlanCard'
import * as client from '../src/api/client'
import * as sse from '../src/api/sse'
import { clearChats } from '../src/lib/chatStore'
import type { Plan, PlanStep, SSEEvent } from '../src/api/types'

const step = (change: Partial<PlanStep>): PlanStep => ({
  kind: 'tool',
  title: 'Remove the duplicates',
  tool: '',
  do: '',
  evidence: '',
  attach: '',
  prompt: '',
  result: '',
  tool_id: null,
  link: null,
  contact: null,
  ...change,
})

const TOOL = step({
  tool: 'CSV Cleaner',
  do: 'Upload your file.',
  evidence: 'Remove duplicate rows',
  tool_id: 't1',
  link: 'https://example.com/tools/csv-cleaner',
})
const PROMPT = step({
  kind: 'prompt',
  title: 'Sort by date',
  attach: 'the clean file.',
  prompt: 'Sort the rows by date.',
})
const PLAN: Plan = {
  goal: 'A clean, sorted file',
  steps: [TOOL, PROMPT, step({ kind: 'by_hand', title: 'Post it', do: 'Post it in Slack.' })],
  open: [
    {
      need: 'Send it on Friday',
      why: 'The day is fixed.',
      tool: 'Report Mailer',
      request: 'Please add a setting for the day.',
      contact: 'owner@example.com',
    },
  ],
  uses_tools: true,
}

const show = (plan: Plan) =>
  render(
    <MemoryRouter>
      <PlanCard plan={plan} />
    </MemoryRouter>,
  )

describe('PlanCard', () => {
  it('shows a tool, a prompt, a step by hand and what is open', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText } })
    show(PLAN)
    expect(screen.getByRole('link', { name: 'Open CSV Cleaner' })).toHaveAttribute(
      'href',
      TOOL.link,
    )
    expect(screen.getByText('by hand')).toBeInTheDocument()
    expect(screen.getByText('Not solved yet: Send it on Friday')).toBeInTheDocument()
    expect(screen.getByText('Request for owner@example.com')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Copy the prompt' }))
    await waitFor(() => expect(writeText).toHaveBeenCalledWith('Sort the rows by date.'))
    vi.unstubAllGlobals()
  })

  it('says when no tool is used, and never makes a link of anything but https', () => {
    show({ ...PLAN, steps: [PROMPT], open: [], uses_tools: false })
    expect(screen.getByText(/No RankUno tool does this/)).toBeInTheDocument()
    show({ ...PLAN, steps: [{ ...TOOL, link: 'javascript:alert(1)', contact: 'a@b.c' }], open: [] })
    expect(screen.queryByRole('link', { name: 'Open CSV Cleaner' })).toBeNull()
    expect(screen.getByText(/Ask a@b.c for/)).toBeInTheDocument()
  })
})

describe('the agent in the chat', () => {
  beforeEach(() => {
    clearChats()
    vi.restoreAllMocks()
    Element.prototype.scrollIntoView = vi.fn()
    vi.spyOn(client.api, 'me').mockResolvedValue({
      id: 'u1',
      email: 's@rankuno.com',
      role: 'staff',
      display_name: 'S',
    })
    vi.spyOn(client.api, 'listTools').mockResolvedValue([])
    vi.spyOn(client.api, 'listConversations').mockResolvedValue([])
  })

  it('shows every step while it works, then the plan', async () => {
    let finish = () => {}
    const wait = new Promise<void>((resolve) => { finish = resolve })
    vi.spyOn(sse, 'streamChat').mockImplementation(async function* (): AsyncGenerator<SSEEvent> {
      const conversation_id = 'c1'
      yield { type: 'step', kind: 'find_tools', text: 'Looking for a tool', conversation_id }
      await wait
      yield { type: 'plan', plan: PLAN, conversation_id }
      yield { type: 'token', text: 'plain text', conversation_id }
      yield {
        type: 'done',
        conversation_id,
        message_id: 'm1',
        input_tokens: 1,
        output_tokens: 1,
        cost_usd: 0,
        abstained: false,
        cache_hit: false,
      }
    })
    render(
      <MemoryRouter>
        <AuthProvider>
          <ChatPage />
        </AuthProvider>
      </MemoryRouter>,
    )
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'Clean my CSV' } })
    fireEvent.click(screen.getByRole('button', { name: 'Send' }))
    expect(await screen.findByText('Looking for a tool')).toBeInTheDocument()
    expect(screen.queryByText('How I got here (1 step)')).toBeNull()
    finish()
    const steps = (await screen.findByText('How I got here (1 step)')).closest('details')!
    expect(within(steps).getByText('Looking for a tool')).toBeInTheDocument()
    expect(screen.getByText('A clean, sorted file')).toBeInTheDocument()
    expect(screen.queryByText('plain text')).toBeNull()
  })
})
