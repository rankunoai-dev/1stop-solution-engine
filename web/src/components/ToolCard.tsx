import type { PublicToolCard } from '../api/types'

const NOT_READY: Record<string, string> = {
  none: 'Nobody has filled in the tool card for this tool yet.',
  draft: 'The tool card is being written or changed. It shows here once it is published.',
  in_review: 'The tool card is being checked. It shows here once it is published.',
}

function Section({ title, text }: { title: string; text: string | string[] }) {
  if (text.length === 0) return null
  return (
    <section>
      <h3>{title}</h3>
      {typeof text === 'string' ? (
        <p>{text}</p>
      ) : (
        <ul>
          {text.map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
      )}
    </section>
  )
}

/** What a tool does, what it needs and where to open it, for every user. */
export function ToolCard({ data, name }: { data: PublicToolCard; name: string }) {
  const { card } = data
  const owner = data.maintainer ?? data.author
  const developer = card !== null && (card.stack || card.how_to_run || card.entry_points.length > 0)
  return (
    <div className="card-view">
      <div className="card-view__head">
        <h2>Tool card</h2>
        {card !== null && card.link.startsWith('https://') && (
          <a className="btn btn--primary" href={card.link} target="_blank" rel="noopener noreferrer">
            Open {name}
          </a>
        )}
      </div>
      {card === null ? (
        <p className="card-view__problem">
          {NOT_READY[data.state] ?? 'The tool card is not published.'}
        </p>
      ) : (
        <>
          {card.problem !== '' && <p className="card-view__problem">{card.problem}</p>}
          <div className="card-view__pairs">
            <Section title="What it can do" text={card.capabilities} />
            <Section title="What it cannot do" text={card.limitations} />
            <Section title="What you give it" text={card.inputs} />
            <Section title="What you get" text={card.outputs} />
            <Section title="What it must never do" text={card.guardrails} />
          </div>
          {!card.link.startsWith('https://') && (
            <p className="card-view__note">
              The link to this tool is not saved yet. Ask {owner ?? 'the 1Stop admin'} for it.
            </p>
          )}
          {developer && (
            <details>
              <summary>For developers</summary>
              <div className="card-view__pairs">
                <Section title="Built with" text={card.stack} />
                {card.how_to_run !== '' && (
                  <section>
                    <h3>How to run it</h3>
                    <pre>{card.how_to_run}</pre>
                  </section>
                )}
                <Section title="Main files or commands" text={card.entry_points} />
              </div>
            </details>
          )}
        </>
      )}
      <p className="card-view__note">
        Owner: {owner ?? 'not known'}. Status: {data.status.replace(/_/g, ' ')}.
      </p>
    </div>
  )
}
