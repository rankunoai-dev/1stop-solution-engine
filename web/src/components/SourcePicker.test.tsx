import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, vi } from 'vitest'
import { api } from '../api/client'
import type { DriveItem, SourceStatus } from '../api/types'
import { SourcePicker } from './SourcePicker'

function item(id: string, over: Partial<DriveItem> = {}): DriveItem {
  return { id, name: id, kind: 'file', folder: '', parent_id: null, readable: true, ...over }
}

const DRIVE = [
  item('docs', { kind: 'folder' }),
  item('plan.docx', { parent_id: 'docs', folder: 'docs' }),
  item('photo.png', { readable: false }),
  item('notes.md'),
]
const REPOS = [
  { name: 'acme/one', branch: 'main', private: true },
  { name: 'acme/two', branch: 'dev', private: false },
]

function box(name: RegExp): HTMLInputElement {
  return screen.getByRole<HTMLInputElement>('checkbox', { name })
}

async function openList(name: RegExp) {
  const button = await screen.findByRole('button', { name })
  await waitFor(() => expect(button).toHaveProperty('disabled', false))
  fireEvent.click(button)
}

describe('SourcePicker', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    vi.spyOn(api, 'driveItems').mockResolvedValue(DRIVE)
    vi.spyOn(api, 'githubRepos').mockResolvedValue(REPOS)
  })

  it('adds everything that is ticked in both lists in one step', async () => {
    const create = vi.spyOn(api, 'createSources').mockResolvedValue({ added: 4, already_added: 0 })
    const onAdded = vi.fn()
    render(<SourcePicker toolId="t1" sources={[]} onAdded={onAdded} />)

    await openList(/Google Drive/)
    fireEvent.click(box(/plan.docx/))
    fireEvent.click(box(/📁 docs/))
    fireEvent.click(box(/notes.md/))
    expect(box(/plan.docx/).disabled).toBe(true) // comes with its folder
    expect(box(/photo.png/).disabled).toBe(true)
    fireEvent.mouseDown(document.body)

    await openList(/GitHub/)
    fireEvent.click(box(/acme.one/))
    fireEvent.click(box(/acme.two/))
    fireEvent.click(screen.getByRole('button', { name: 'Add 4 sources' }))

    await waitFor(() => expect(onAdded).toHaveBeenCalled())
    expect(create).toHaveBeenCalledWith({
      tool_id: 't1',
      repos: [{ name: 'acme/one', branch: 'main' }, { name: 'acme/two', branch: 'dev' }],
      drive: [
        { id: 'docs', name: 'docs', kind: 'folder' },
        { id: 'notes.md', name: 'notes.md', kind: 'file' },
      ],
    })
  })

  it('finds an option by its name and shows what is added already', async () => {
    const sources = [{ tool_id: 't1', locator: { repo: 'acme/one' } }] as unknown as SourceStatus[]
    render(<SourcePicker toolId="t1" sources={sources} onAdded={() => {}} />)
    await openList(/GitHub/)
    expect(box(/acme.one/).disabled).toBe(true)
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'TWO' } })
    expect(screen.getAllByRole('checkbox')).toHaveLength(1)
  })

  it('keeps GitHub usable when Drive is not set up', async () => {
    vi.spyOn(api, 'driveItems').mockRejectedValue(new Error('Google Drive is not set up'))
    render(<SourcePicker toolId="t1" sources={[]} onAdded={() => {}} />)
    expect(await screen.findByText('Google Drive is not set up')).toBeTruthy()
    await openList(/GitHub/)
    expect(box(/acme.two/).disabled).toBe(false)
  })
})
