import { useState } from 'react'
import type { PromptCard, PromptCardResult } from '../api/types'
import { parseRunGuide } from '../lib/runGuide'
import { CopyButton } from './CopyButton'
import { NeedsList } from './NeedsList'
import { SafeMarkdown } from './SafeMarkdown'

function headline(result: PromptCardResult): string {
  const tool = result.tool_name ?? 'A tool'
  switch (result.outcome) {
    case 'run_guide':
      return result.guides.length > 1
        ? `${result.guides.map((g) => g.tool_name).join(' and ')} do this together`
        : `${tool} already does this`
    case 'prompt_card':
      return result.card === null
        ? 'You can do this with one prompt'
        : `${tool} is close, and you can add the rest with a prompt`
    case 'not_bridgeable':
      return `${tool} is close, but the rest needs a developer`
    case 'no_match':
      return 'No RankUno tool does this yet'
    case 'unclear':
      return 'One question first'
    case 'cap_reached':
      return 'The AI budget is used up for now'
    default:
      return 'No answer this time'
  }
}

function RunGuideView({ guide, title }: { guide: string; title: string }) {
  const { steps, youShouldSee } = parseRunGuide(guide)
  return (
    <section className="solve-part">
      <h3>{title}</h3>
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

/** One prompt for the user's own file. */
function QuickView({ result, pasteText }: { result: PromptCardResult; pasteText: string }) {
  return (
    <>
      <section className="solve-part">
        <h3>What to do</h3>
        <ol className="solve-steps">
          {result.your_steps.map((step) => (
            <li key={step}><SafeMarkdown text={step} /></li>
          ))}
        </ol>
      </section>
      <section className="prompt-card" aria-label="The prompt">
        <header className="prompt-card__head">
          <h3>The prompt</h3>
          <CopyButton text={pasteText} label="Copy the prompt" className="btn btn--primary" />
        </header>
        <pre className="prompt-card__text" tabIndex={0}>{pasteText}</pre>
      </section>
      {result.you_should_see !== null && (
        <p className="solve-ending">
          <strong>You should see:</strong> {result.you_should_see}
        </p>
      )}
    </>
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
  const { outcome, card, guides, contact } = result
  const tool = result.tool_name ?? 'this tool'
  // These answers have nothing but one text.
  const plain = outcome === 'unclear' || outcome === 'cap_reached' || outcome === 'failed'
  return (
    <article className="solve-result">
      <h2 className="solve-result__title">{headline(result)}</h2>
      {plain ? (
        <p className="solve-result__why"><SafeMarkdown text={result.message} /></p>
      ) : (
        result.explanation !== null && <p className="solve-result__why">{result.explanation}</p>
      )}
      {outcome === 'unclear' && (
        <p className="solve-result__why">Add the answer to your text above and ask again.</p>
      )}
      <NeedsList needs={result.needs} goal={result.goal} limits={result.limits} />

      {outcome === 'prompt_card' && card === null && result.paste_text !== null && (
        <QuickView result={result} pasteText={result.paste_text} />
      )}
      {outcome === 'prompt_card' && card !== null && result.paste_text !== null && (
        <CardView card={card} yourSteps={result.your_steps} pasteText={result.paste_text} />
      )}
      {outcome === 'not_bridgeable' && (
        <section className="solve-part">
          <h3>Who to ask for the rest</h3>
          <p>
            The missing part is too big to add with a prompt. Ask{' '}
            {contact !== null ? <a href={`mailto:${contact}`}>{contact}</a> : 'the 1Stop admin'},
            who looks after {tool}.
          </p>
        </section>
      )}
      {guides.map((g) => (
        <RunGuideView
          key={g.tool_name}
          guide={g.guide}
          title={
            outcome === 'not_bridgeable'
              ? `What you can already use: ${g.tool_name}`
              : `How to run ${g.tool_name}`
          }
        />
      ))}
      {outcome === 'no_match' && (
        <section className="solve-part">
          <h3>What you can do</h3>
          <p>
            If 1Stop understood you wrongly, say it in other words. Otherwise tell the 1Stop admin
            what you need, so a tool can be built.
          </p>
        </section>
      )}
    </article>
  )
}
