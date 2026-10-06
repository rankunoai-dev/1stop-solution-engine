import { render, screen, fireEvent } from '@testing-library/react'
import { SourcesPanel } from './SourcesPanel'
import type { SourceItem } from '../api/types'

const ITEMS: SourceItem[] = [
  { label: 1, tool: 'rank-engine', title: 'Quick start', path: '/docs/quickstart.md', doc_date: '2024-01-01' },
  { label: 2, tool: 'rank-engine', title: 'Config guide', path: '/docs/config.md', doc_date: null },
]

describe('SourcesPanel', () => {
  it('renders nothing when items is empty', () => {
    const { container } = render(<SourcesPanel items={[]} />)
    expect(container.firstChild).toBeNull()
  })

  it('shows source count in the toggle button', () => {
    render(<SourcesPanel items={ITEMS} />)
    expect(screen.getByText(/2 sources/i)).toBeTruthy()
  })

  it('hides list when closed (default)', () => {
    const { container } = render(<SourcesPanel items={ITEMS} />)
    expect(container.querySelector('.sources-panel__list')).toBeNull()
  })

  it('shows list when open prop is true', () => {
    render(<SourcesPanel items={ITEMS} open />)
    expect(screen.getByText('Quick start')).toBeTruthy()
    expect(screen.getByText('Config guide')).toBeTruthy()
  })

  it('calls onToggle when toggle button is clicked', () => {
    const onToggle = vi.fn()
    render(<SourcesPanel items={ITEMS} onToggle={onToggle} />)
    fireEvent.click(screen.getByRole('button'))
    expect(onToggle).toHaveBeenCalledTimes(1)
  })

  it('shows singular "source" for a single item', () => {
    render(<SourcesPanel items={[ITEMS[0]]} />)
    expect(screen.getByText(/1 source$/)).toBeTruthy()
  })

  it('shows doc_date when present', () => {
    render(<SourcesPanel items={ITEMS} open />)
    expect(screen.getByText('2024-01-01')).toBeTruthy()
  })
})
