import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import { ToolCard } from '../src/components/ToolCard'
import type { PublicToolCard } from '../src/api/types'

const DATA: PublicToolCard = {
  tool_id: 't1',
  status: 'active',
  author: null,
  maintainer: 'owner@example.com',
  state: 'published',
  card: {
    problem: 'CSV files have repeated rows.',
    inputs: 'One CSV file.',
    outputs: 'A clean copy.',
    link: 'https://example.com/tools/csv-cleaner',
    how_to_run: 'python clean.py',
    stack: 'Python',
    entry_points: [],
    capabilities: ['Remove duplicate rows'],
    guardrails: [],
    limitations: ['Does not sort rows'],
  },
}

describe('ToolCard', () => {
  it('shows what the tool does, its limits, its link and its owner', () => {
    render(<ToolCard data={DATA} name="CSV Cleaner" />)
    expect(screen.getByRole('link', { name: 'Open CSV Cleaner' })).toHaveAttribute(
      'href',
      DATA.card!.link,
    )
    expect(screen.getByText('Does not sort rows')).toBeInTheDocument()
    expect(screen.getByText(/owner@example.com/)).toBeInTheDocument()
    expect(screen.queryByText('What it must never do')).toBeNull()
  })

  it('names the owner when there is no safe link', () => {
    render(<ToolCard data={{ ...DATA, card: { ...DATA.card!, link: 'javascript:x' } }} name="X" />)
    expect(screen.queryByRole('link')).toBeNull()
    expect(screen.getByText(/Ask owner@example.com for it/)).toBeInTheDocument()
  })

  it('says why there is no card yet', () => {
    render(<ToolCard data={{ ...DATA, state: 'none', card: null }} name="X" />)
    expect(screen.getByText(/Nobody has filled in/)).toBeInTheDocument()
  })
})
