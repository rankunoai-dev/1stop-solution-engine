import type { PromptCardResult } from '../api/types'

function coverage(score: number): { label: string; kind: string } {
  if (score >= 0.8) return { label: 'Covered', kind: 'yes' }
  if (score >= 0.4) return { label: 'Partly', kind: 'partly' }
  return { label: 'Missing', kind: 'no' }
}

/** How much of the problem the closest tool covers, and which wishes it misses. */
export function MatchSummary({ result }: { result: PromptCardResult }) {
  const { score_percent: score, partial_percent: partial, full_percent: full } = result
  const kind = { full_match: 'yes', partial_match: 'partly', no_match: 'no' }[result.match_state]
  return (
    <section className="match" aria-label="How well the closest tool fits">
      <p className="match__score">
        <strong>{score}%</strong> of your problem is covered
        {result.tool_name !== null && <> by {result.tool_name}</>}
      </p>
      <div className="match__track" aria-hidden="true">
        <div className={`match__fill match__fill--${kind}`} style={{ width: `${score}%` }} />
        <span className="match__border" style={{ left: `${partial}%` }} />
        <span className="match__border" style={{ left: `${full}%` }} />
      </div>
      <div className="match__zones" aria-hidden="true">
        <span style={{ width: `${partial}%` }}>No fit</span>
        <span style={{ width: `${full - partial}%` }}>Needs a change</span>
        <span style={{ width: `${100 - full}%` }}>Ready to use</span>
      </div>
      {result.requirements.length > 0 && (
        <ul className="match__wishes">
          {result.requirements.map((r) => {
            const c = coverage(r.score)
            return (
              <li key={r.text}>
                <span>{r.text}</span>
                <span className={`match__tag match__tag--${c.kind}`}>{c.label}</span>
              </li>
            )
          })}
        </ul>
      )}
      {result.missing_words.length > 0 && (
        <p className="match__words">
          Its documents never mention: {result.missing_words.join(', ')}.
        </p>
      )}
    </section>
  )
}
