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
  message: '',
  goal: null,
  needs: [],
  limits: [],
  explanation: null,
  tool_id: null,
  tool_name: null,
  contact: null,
  guides: [],
  card: null,
  your_steps: [],
  paste_text: null,
  you_should_see: null,
  steps: [],
  cached: false,
}
const NEED = { text: 'Sort by date', tool_name: 'CSV Cleaner', evidence: null, how: null, reason: null }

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
      tool_name: 'CSV Cleaner',
      needs: [{ ...NEED, status: 'prompt' }],
      your_steps: ['Open Claude'],
      paste_text: 'the whole card',
      card: {
        context: 'c', gap: 'g', guardrails: [], ask: 'Add a sort option',
        files_to_read: ['clean.py'], verification: ['Rows are sorted'],
      },
    })
    expect(title).toHaveTextContent('CSV Cleaner is close, and you can add the rest with a prompt')
    expect(screen.getByText('Add with a prompt')).toBeInTheDocument()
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
    const none = { ...NEED, tool_name: null, status: 'none' as const }
    expect(await solve({ needs: [none] })).toHaveTextContent('No RankUno tool does this yet')
    expect(screen.getByText('No tool')).toBeInTheDocument()
  })

  it('shows one prompt when no tool has to change', async () => {
    const result = await solve({
      outcome: 'prompt_card',
      your_steps: ['Attach your own file.'],
      paste_text: 'Sort the rows by year.',
      you_should_see: 'The oldest year first.',
    })
    expect(result).toHaveTextContent('You can do this with one prompt')
    expect(screen.getByText('Sort the rows by year.')).toBeInTheDocument()
    expect(screen.queryByText(/Part A/)).not.toBeInTheDocument()
  })

  it('asks back when the request is unclear', async () => {
    expect(await solve({ outcome: 'unclear', message: 'Which report?' })).toHaveTextContent('One question')
    expect(screen.getByText('Which report?')).toBeInTheDocument()
  })

  it('shows the command of a run guide', async () => {
    await solve({
      outcome: 'run_guide',
      tool_name: 'CSV Cleaner',
      needs: [{ ...NEED, status: 'covered', evidence: 'It sorts rows.', how: 'Add --sort' }],
      guides: [
        {
          tool_name: 'CSV Cleaner',
          guide: '1. Unpack it.\n2. Type this:\n\n       python clean.py\n\n**You should see:** A file.',
        },
      ],
    })
    expect(screen.getByText('python clean.py')).toBeInTheDocument()
    expect(screen.getByText('A file.')).toBeInTheDocument()
    expect(screen.getByText(/It sorts rows/)).toBeInTheDocument()
    expect(screen.getByText('Add --sort')).toBeInTheDocument()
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
