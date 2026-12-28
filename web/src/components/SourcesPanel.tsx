import type { SourceItem } from '../api/types'
import { sourceHref } from '../lib/sourceHref'

interface Props {
  items: SourceItem[]
  open?: boolean
  onToggle?: () => void
}

export function SourcesPanel({ items, open = false, onToggle }: Props) {
  if (items.length === 0) return null

  return (
    <div className="sources-panel">
      <button type="button" className="sources-panel__toggle" onClick={onToggle}>
        <span className="sources-panel__label">
          {items.length} source{items.length !== 1 ? 's' : ''}
        </span>
        <span className="sources-panel__chevron" aria-hidden="true">
          {open ? '▲' : '▼'}
        </span>
      </button>
      {open && (
        <ul className="sources-panel__list">
          {items.map((item) => {
            const href = sourceHref(item.url)
            return (
            <li key={item.label} className="sources-panel__item">
              <span className="sources-panel__badge">[{item.label}]</span>
              <span className="sources-panel__title">
                {href !== null ? (
                  <a href={href} target="_blank" rel="noopener noreferrer">
                    {item.title || item.path}
                  </a>
                ) : (
                  item.title
                )}
              </span>
              <span className="sources-panel__tool">{item.tool}</span>
              {item.doc_date !== null && (
                <span className="sources-panel__date">{item.doc_date}</span>
              )}
            </li>
            )
          })}
        </ul>
      )}
    </div>
  )
}
