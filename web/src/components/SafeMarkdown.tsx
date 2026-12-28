import type { ReactNode } from 'react'
import type { CitationItem } from '../api/types'
import { sourceHref } from '../lib/sourceHref'

const ALLOWED_HOST_SUFFIXES = ['rankuno.com']
// Anyone can publish on github.com, so only our own organisation's pages are linked.
const ALLOWED_GITHUB_ORGS = ['rankunoai-dev']

function isAllowedHref(href: string): boolean {
  try {
    const url = new URL(href)
    if (url.protocol !== 'https:') return false
    const host = url.hostname.toLowerCase()
    if (host === 'github.com') {
      return ALLOWED_GITHUB_ORGS.includes((url.pathname.split('/')[1] ?? '').toLowerCase())
    }
    return ALLOWED_HOST_SUFFIXES.some(
      (suffix) => host === suffix || host.endsWith(`.${suffix}`),
    )
  } catch {
    return false
  }
}

function citationTitle(c: CitationItem): string {
  const parts = [c.tool, c.title, c.path].filter((p): p is string => Boolean(p))
  return parts.length > 0 ? parts.join(' — ') : `Source [${c.label}]`
}

function inlineNodes(
  text: string,
  keyPfx: string,
  citationMap: Map<number, CitationItem>,
): ReactNode[] {
  const RE = /\*\*(.+?)\*\*|`([^`]+)`|\[([^\]]+)\]\(([^)]+)\)|(?:(?<!\w)|(?=\[\d{1,2}\](?:\[|[.;!?)](?!\w)|\s*$)))\[(\d{1,2})\](?!\()/g
  const out: ReactNode[] = []
  let pos = 0
  let idx = 0

  for (const m of text.matchAll(RE)) {
    const i = m.index ?? 0
    if (i > pos) out.push(text.slice(pos, i))
    const k = `${keyPfx}-${idx++}`
    if (m[1] !== undefined) {
      out.push(<strong key={k}>{m[1]}</strong>)
    } else if (m[2] !== undefined) {
      out.push(
        <code key={k} className="md-inline-code">
          {m[2]}
        </code>,
      )
    } else if (m[3] !== undefined) {
      const href = m[4] ?? ''
      if (isAllowedHref(href)) {
        out.push(
          <a key={k} href={href} target="_blank" rel="noopener noreferrer" className="md-link">
            {m[3]}
          </a>,
        )
      } else {
        out.push(m[3])
      }
    } else if (m[5] !== undefined) {
      const label = Number(m[5])
      const cited = citationMap.get(label)
      if (cited !== undefined) {
        const href = sourceHref(cited.url)
        out.push(
          <sup key={k} className="md-citation" title={citationTitle(cited)}>
            {href !== null ? (
              <a href={href} target="_blank" rel="noopener noreferrer">
                [{label}]
              </a>
            ) : (
              `[${label}]`
            )}
          </sup>,
        )
      } else {
        out.push(m[0])
      }
    }
    pos = i + m[0].length
  }
  if (pos < text.length) out.push(text.slice(pos))
  return out
}

function linesNodes(
  segment: string,
  keyPfx: string,
  citationMap: Map<number, CitationItem>,
): ReactNode[] {
  const lines = segment.split('\n')
  const out: ReactNode[] = []
  lines.forEach((line, i) => {
    out.push(...inlineNodes(line, `${keyPfx}-ln${i}`, citationMap))
    if (i < lines.length - 1) out.push(<br key={`${keyPfx}-br${i}`} />)
  })
  return out
}

interface Props {
  text: string
  citations?: CitationItem[]
}

export function SafeMarkdown({ text, citations = [] }: Props) {
  const citationMap = new Map<number, CitationItem>()
  for (const c of citations) {
    citationMap.set(c.label, c)
  }

  const FENCE_RE = /```[\w]*\n?([\s\S]*?)```/g
  const blocks: ReactNode[] = []
  let pos = 0
  let fIdx = 0

  for (const m of text.matchAll(FENCE_RE)) {
    const i = m.index ?? 0
    if (i > pos) {
      blocks.push(...linesNodes(text.slice(pos, i), `pre${fIdx}`, citationMap))
    }
    blocks.push(
      <pre key={`fence-${fIdx}`}>
        <code>{m[1]}</code>
      </pre>,
    )
    pos = i + m[0].length
    fIdx++
  }

  if (pos < text.length) {
    blocks.push(...linesNodes(text.slice(pos), `tail${fIdx}`, citationMap))
  }

  return <span className="safe-markdown">{blocks}</span>
}
