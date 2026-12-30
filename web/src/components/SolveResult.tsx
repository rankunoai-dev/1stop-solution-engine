import { useState } from 'react'
import type { PromptCard, PromptCardResult } from '../api/types'
import { parseRunGuide } from '../lib/runGuide'
import { CopyButton } from './CopyButton'
import { MatchSummary } from './MatchSummary'
import { SafeMarkdown } from './SafeMarkdown'

function headline(result: PromptCardResult): string {
  const tool = result.tool_name ?? 'A tool'
  switch (result.outcome) {
    case 'run_guide':
      return `${tool} already does this`
    case 'prompt_card':
      return `${tool} is close, and you can add the rest`
    case 'not_bridgeable':
      return `${tool} is close, but the rest needs a developer`
    case 'no_match':
      return 'No RankUno tool does this yet'
    case 'cap_reached':
      return 'The AI budget is used up for now'
    default:
      return 'No answer this time'
  }
}

function RunGuideView({ guide }: { guide: string }) {
  const { steps, youShouldSee } = parseRunGuide(guide)
  return (
    <section className="solve-part">
      <h3>How to run it</h3>
      <ol className="solve-steps">
        {steps.map((step) => (
          <li key={step.text}>
            <SafeMarkdown text={step.text} />
            {step.command !== null && (
              <div className="solve-command">
                <code>{step.command}</code>
                <CopyButton text={step.command} label="Copy" />
              </div>
            )}
          </li>
        ))}
      </ol>
      {youShouldSee !== null && (
        <p className="solve-ending">
          <strong>You should see:</strong> {youShouldSee}
        </p>
      )}
    </section>
  )
}

function CardView({
  card,
  yourSteps,
  pasteText,
}: {
  card: PromptCard
  yourSteps: string[]
  pasteText: string
}) {
  const [done, setDone] = useState<ReadonlySet<number>>(new Set())
  const toggle = (index: number) => {
    const next = new Set(done)
    if (!next.delete(index)) next.add(index)
    setDone(next)
  }
  return (
    <>
      <section className="solve-part">
        <h3>The change</h3>
        <p><SafeMarkdown text={card.ask} /></p>
      </section>

      <section className="solve-part">
        <h3>Part A: what you do</h3>
        <p className="solve-part__hint">No coding needed. Tick each step as you go.</p>
        <ol className="solve-checklist">
          {yourSteps.map((step, index) => (
            <li key={step} className={done.has(index) ? 'is-done' : undefined}>
              <label>
                <input type="checkbox" checked={done.has(index)} onChange={() => toggle(index)} />
                <span>
                  {index + 1}. <SafeMarkdown text={step} />
                </span>
              </label>
            </li>
          ))}
        </ol>
      </section>

      <section className="prompt-card" aria-label="Part B: the prompt card">
        <header className="prompt-card__head">
          <div>
            <h3>Part B: the prompt card</h3>
            <p>This is for the AI. Paste all of it into the chat and change nothing.</p>
          </div>
          <CopyButton text={pasteText} label="Copy the card" className="btn btn--primary" />
        </header>
        <pre className="prompt-card__text" tabIndex={0}>{pasteText}</pre>
      </section>

      <section className="solve-part">
        <h3>How to check it worked</h3>
        <ul className="solve-checks">
          {card.verification.map((check) => (
            <li key={check}><SafeMarkdown text={check} /></li>
          ))}
        </ul>
      </section>
    </>
  )
}

export function SolveResult({ result }: { result: PromptCardResult }) {
  const { outcome, card, guide, contact } = result
  // Nothing was measured when the AI budget or the AI itself stopped the run early.
  const plain = outcome === 'cap_reached' || outcome === 'failed'
  return (
    <article className="solve-result">
      <h2 className="solve-result__title">{headline(result)}</h2>
      {result.explanation !== null && <p className="solve-result__why">{result.explanation}</p>}
      {plain && <p className="solve-result__why"><SafeMarkdown text={result.message} /></p>}
      {outcome === 'no_match' ? (
        // A low score is only a few shared words, so it is not shown as "covered".
        <p className="solve-result__why solve-result__why--last">
          {result.score_percent > 0
            ? `The closest tool only shares a few words with your problem (${result.score_percent}% match, and at least ${result.partial_percent}% is needed).`
            : 'Nothing in the tools\u2019 documents matches your problem.'}
        </p>
      ) : (
        <MatchSummary result={result} />
      )}

      {outcome === 'run_guide' && guide !== null && <RunGuideView guide={guide} />}
      {outcome === 'prompt_card' && card !== null && result.paste_text !== null && (
        <CardView card={card} yourSteps={result.your_steps} pasteText={result.paste_text} />
      )}
      {outcome === 'not_bridgeable' && (
        <section className="solve-part">
          <h3>Who to ask</h3>
          <p>
            This change is too big to do yourself. Ask{' '}
            {contact !== null ? <a href={`mailto:${contact}`}>{contact}</a> : 'the 1Stop admin'},
            who looks after {result.tool_name ?? 'this tool'}.
          </p>
        </section>
      )}
      {outcome === 'no_match' && (
        <section className="solve-part">
          <h3>What you can do</h3>
          <p>
            Describe the problem in other words and try again, or tell the 1Stop admin what you
            need so a tool can be built.
          </p>
        </section>
      )}
    </article>
  )
}
