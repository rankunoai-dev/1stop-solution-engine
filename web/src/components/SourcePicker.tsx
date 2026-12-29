import { useEffect, useState } from 'react'
import { api } from '../api/client'
import type { DriveItem, RepoItem, SourceStatus } from '../api/types'
import { MultiSelect, type Option } from './MultiSelect'

interface Props {
  toolId: string
  /** The sources that exist already; those of this tool cannot be picked again. */
  sources: SourceStatus[]
  onAdded: (message: string) => void
}

const NONE: ReadonlySet<string> = new Set()

function plural(count: number, word: string): string {
  return `${count} ${word}${count === 1 ? '' : 's'}`
}

function message(err: unknown): string {
  return err instanceof Error ? err.message : 'Could not load the list'
}

/** Two lists side by side: Google Drive and GitHub. Everything ticked is added in one step. */
export function SourcePicker({ toolId, sources, onAdded }: Props) {
  const [drive, setDrive] = useState<DriveItem[] | null>(null)
  const [repos, setRepos] = useState<RepoItem[] | null>(null)
  const [driveError, setDriveError] = useState<string | null>(null)
  const [repoError, setRepoError] = useState<string | null>(null)
  const [pickedDrive, setPickedDrive] = useState<Set<string>>(new Set(NONE))
  const [pickedRepos, setPickedRepos] = useState<Set<string>>(new Set(NONE))
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    // Separate requests, so that one list still works when the other fails.
    api.driveItems().then(setDrive, (err: unknown) => setDriveError(message(err)))
    api.githubRepos().then(setRepos, (err: unknown) => setRepoError(message(err)))
  }, [])

  const mine = sources.filter((s) => s.tool_id === toolId)
  const added = new Set(
    mine.flatMap((s) => [s.locator.folder_id, s.locator.file_id, s.locator.repo]).map(String),
  )

  const driveOptions: Option[] | null = drive && drive.map((item) => {
    let disabled: string | undefined
    if (added.has(item.id)) disabled = 'already added'
    else if (!item.readable) disabled = 'type not supported'
    else if (item.kind === 'file' && item.parent_id !== null) {
      if (pickedDrive.has(item.parent_id)) disabled = 'in a selected folder'
      else if (added.has(item.parent_id)) disabled = 'in an added folder'
    }
    return {
      id: item.id,
      label: item.kind === 'folder' ? `📁 ${item.name}` : item.name,
      detail: item.folder,
      disabled,
    }
  })
  const repoOptions: Option[] | null = repos && repos.map((repo) => ({
    id: repo.name,
    label: repo.name,
    detail: repo.branch,
    disabled: added.has(repo.name) ? 'already added' : undefined,
  }))

  function chosen(options: Option[] | null, picked: Set<string>): Set<string> {
    const usable = (options ?? []).filter((o) => o.disabled === undefined && picked.has(o.id))
    return new Set(usable.map((o) => o.id))
  }
  const driveIds = chosen(driveOptions, pickedDrive)
  const repoNames = chosen(repoOptions, pickedRepos)
  const total = driveIds.size + repoNames.size

  async function add() {
    setSaving(true)
    setError(null)
    try {
      const result = await api.createSources({
        tool_id: toolId,
        repos: (repos ?? [])
          .filter((r) => repoNames.has(r.name))
          .map(({ name, branch }) => ({ name, branch })),
        drive: (drive ?? [])
          .filter((d) => driveIds.has(d.id))
          .map(({ id, name, kind }) => ({ id, name, kind })),
      })
      setPickedDrive(new Set())
      setPickedRepos(new Set())
      onAdded(`Added ${plural(result.added, 'source')}. The first sync has started.`)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to add the sources')
    } finally {
      setSaving(false)
    }
  }

  return (
    <>
      <div className="source-picker">
        <MultiSelect
          label="Google Drive"
          options={driveOptions}
          error={driveError}
          selected={driveIds}
          onChange={setPickedDrive}
        />
        <MultiSelect
          label="GitHub"
          options={repoOptions}
          error={repoError}
          selected={repoNames}
          onChange={setPickedRepos}
        />
      </div>
      <p className="multi-select__note">
        A Drive folder gives the files directly inside it. Tick its subfolders to add them too.
      </p>
      {error !== null && <p className="form-error">{error}</p>}
      <div>
        <button
          type="button"
          className="btn btn--primary btn--sm"
          disabled={saving || total === 0 || toolId === ''}
          onClick={() => { void add() }}
        >
          {saving ? 'Adding…' : total === 0 ? 'Add selected' : `Add ${plural(total, 'source')}`}
        </button>
      </div>
    </>
  )
}
