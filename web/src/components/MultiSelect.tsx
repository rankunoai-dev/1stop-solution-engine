import { useEffect, useId, useRef, useState } from 'react'

export interface Option {
  id: string
  label: string
  /** Small text after the label, for example the folder or the branch. */
  detail?: string
  /** Why the option cannot be picked; shown in place of the detail. */
  disabled?: string
}

interface Props {
  label: string
  /** null while the list is loading. */
  options: Option[] | null
  error?: string | null
  selected: Set<string>
  onChange: (selected: Set<string>) => void
}

/** A dropdown in which several options can be ticked, with a search box. */
export function MultiSelect({ label, options, error = null, selected, onChange }: Props) {
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')
  const root = useRef<HTMLDivElement>(null)
  const id = useId()

  useEffect(() => {
    if (!open) return
    function closeOutside(e: MouseEvent) {
      if (!root.current?.contains(e.target as Node)) setOpen(false)
    }
    document.addEventListener('mousedown', closeOutside)
    return () => document.removeEventListener('mousedown', closeOutside)
  }, [open])

  function toggle(optionId: string) {
    const next = new Set(selected)
    if (!next.delete(optionId)) next.add(optionId)
    onChange(next)
  }

  const needle = query.trim().toLowerCase()
  const shown = (options ?? []).filter((o) =>
    `${o.detail ?? ''} ${o.label}`.toLowerCase().includes(needle),
  )
  let summary = 'Choose…'
  if (error !== null) summary = 'Not available'
  else if (options === null) summary = 'Loading…'
  else if (selected.size > 0) summary = `${selected.size} selected`

  return (
    <div
      className="multi-select"
      ref={root}
      onKeyDown={(e) => {
        if (e.key === 'Escape') setOpen(false)
      }}
    >
      <span className="form-label" id={`${id}-label`}>{label}</span>
      <button
        type="button"
        id={`${id}-button`}
        className="form-select multi-select__button"
        aria-expanded={open}
        aria-labelledby={`${id}-label ${id}-button`}
        disabled={options === null || error !== null}
        onClick={() => setOpen((v) => !v)}
      >
        {summary}
      </button>
      {error !== null && <p className="multi-select__note">{error}</p>}
      {open && (
        <div className="multi-select__panel">
          <input
            className="form-input"
            type="search"
            placeholder="Search"
            aria-label={`Search in ${label}`}
            value={query}
            autoFocus
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') e.preventDefault() // do not send the form
            }}
          />
          <div className="multi-select__list" role="group" aria-labelledby={`${id}-label`}>
            {shown.map((o) => (
              <label key={o.id} className="multi-select__option">
                <input
                  type="checkbox"
                  checked={selected.has(o.id) && o.disabled === undefined}
                  disabled={o.disabled !== undefined}
                  onChange={() => toggle(o.id)}
                />
                <span>{o.label}</span>
                <span className="multi-select__detail">{o.disabled ?? o.detail}</span>
              </label>
            ))}
            {shown.length === 0 && <p className="multi-select__note">Nothing found.</p>}
          </div>
        </div>
      )}
    </div>
  )
}
