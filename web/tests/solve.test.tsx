import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { AuthProvider } from '../src/hooks/useAuth'
import { SolvePage } from '../src/pages/SolvePage'
import { parseRunGuide } from '../src/lib/runGuide'
import * as client from '../src/api/client'
import type { PromptCardResult } from '../src/api/types'

const BASE: PromptCardResult = {
  outcome: 'no_match',
  match_state: 'no_match',
  score_percent: 10,
  message: '',
  tool_id: null,
  tool_name: null,
  requirements: [],
  missing_words: [],
  card: null,
  explanation: null,
  guide: null,
  your_steps: [],
  paste_text: null,
  contact: null,
  partial_percent: 40,
  full_percent: 80,
  steps: [],
  cached: false,
}

async function solve(result: Partial<PromptCardResult>) {
  vi.spyOn(client.api, 'solveProblem').mockResolvedValue({ ...BASE, ...result })
  render(
    <MemoryRouter>
      <AuthProvider>
        <SolvePage />
      </AuthProvider>
    </MemoryRouter>,
  )
  fireEvent.change(screen.getByLabelText(/what do you need/i), { target: { value: 'Sort rows' } })
  fireEvent.click(screen.getByRole('button', { name: /find a solution/i }))
  return screen.findByRole('heading', { level: 2 })
}

describe('SolvePage', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    vi.spyOn(client.api, 'listTools').mockResolvedValue([])
    vi.spyOn(client.api, 'me').mockRejectedValue(new Error('no'))
  })

  it('shows the steps, the card to copy and the checks', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText } })
    const title = await solve({
      outcome: 'prompt_card',
      match_state: 'partial_match',
      tool_name: 'CSV Cleaner',
      requirements: [{ text: 'Sort by date', score: 0.1 }],
      your_steps: ['Open Claude'],
      paste_text: 'the whole card',
      card: {
        context: 'c', gap: 'g', guardrails: [], ask: 'Add a sort option',
        files_to_read: ['clean.py'], verification: ['Rows are sorted'],
      },
    })
    expect(title).toHaveTextContent('CSV Cleaner is close, and you can add the rest')
    expect(screen.getByText('Missing')).toBeInTheDocument()
    expect(screen.getByText('Rows are sorted')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Copy the card' }))
    expect(writeText).toHaveBeenCalledWith('the whole card')
    expect(await screen.findByText('Copied')).toBeInTheDocument()
    vi.unstubAllGlobals()
  })

  it('names the person to ask when the change is too big', async () => {
    await solve({ outcome: 'not_bridgeable', tool_name: 'Report Mailer', contact: 'm@example.com' })
    expect(screen.getByRole('link', { name: 'm@example.com' })).toBeInTheDocument()
  })

  it('says so when no tool fits', async () => {
    expect(await solve({})).toHaveTextContent('No RankUno tool does this yet')
    expect(screen.getByText(/10% match, and at least 40% is needed/)).toBeInTheDocument()
    expect(screen.queryByText(/of your problem is covered/)).toBeNull()
  })

  it('shows the command of a run guide', async () => {
    await solve({
      outcome: 'run_guide',
      tool_name: 'CSV Cleaner',
      guide: '1. Unpack it.\n2. Type this:\n\n       python clean.py\n\n**You should see:** A file.',
    })
    expect(screen.getByText('python clean.py')).toBeInTheDocument()
    expect(screen.getByText('A file.')).toBeInTheDocument()
  })
})

describe('parseRunGuide', () => {
  it('keeps the command with its step', () => {
    expect(parseRunGuide('1. A\n2. B\n\n       cmd\n\n**You should see:** C')).toEqual({
      steps: [{ text: 'A', command: null }, { text: 'B', command: 'cmd' }],
      youShouldSee: 'C',
    })
  })
})
