import type { ReactNode } from 'react'

// Only https:// links are allowed; javascript: and data: are silently dropped.
const HTTPS_RE = /^https:\/\//

function inlineNodes(text: string, keyPfx: string): ReactNode[] {
  const RE = /\*\*(.+?)\*\*|`([^`]+)`|\[([^\]]+)\]\(([^)]+)\)/g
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
      if (HTTPS_RE.test(href)) {
        out.push(
          <a key={k} href={href} target="_blank" rel="noopener noreferrer" className="md-link">
            {m[3]}
          </a>,
        )
      } else {
        out.push(m[3])
      }
    }
    pos = i + m[0].length
  }
  if (pos < text.length) out.push(text.slice(pos))
  return out
}

function linesNodes(segment: string, keyPfx: string): ReactNode[] {
  const lines = segment.split('\n')
  const out: ReactNode[] = []
  lines.forEach((line, i) => {
    out.push(...inlineNodes(line, `${keyPfx}-ln${i}`))
    if (i < lines.length - 1) out.push(<br key={`${keyPfx}-br${i}`} />)
  })
  return out
}

interface Props {
  text: string
}

export function SafeMarkdown({ text }: Props) {
  const FENCE_RE = /```[\w]*\n?([\s\S]*?)```/g
  const blocks: ReactNode[] = []
  let pos = 0
  let fIdx = 0

  for (const m of text.matchAll(FENCE_RE)) {
    const i = m.index ?? 0
    if (i > pos) {
      blocks.push(...linesNodes(text.slice(pos, i), `pre${fIdx}`))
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
    blocks.push(...linesNodes(text.slice(pos), `tail${fIdx}`))
  }

  return <span className="safe-markdown">{blocks}</span>
}
