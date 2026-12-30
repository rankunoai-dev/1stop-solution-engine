import { Link } from 'react-router-dom'
import { CopyButton } from './CopyButton'
import type { OpenPart, Plan, PlanStep } from '../api/types'

function CopyBox({ title, text, button }: { title: string; text: string; button: string }) {
  return (
    <div className="plan__prompt">
      <div className="plan__prompt-head">
        <span>{title}</span>
        <CopyButton text={text} label={button} className="btn btn--sm btn--primary" />
      </div>
      <pre className="plan__prompt-text" tabIndex={0}>
        {text}
      </pre>
    </div>
  )
}

/** The way to the tool: its link, or the person who knows it. */
function OpenTool({ step }: { step: PlanStep }) {
  if (step.link !== null && step.link.startsWith('https://')) {
    return (
      <a className="btn btn--sm btn--primary" href={step.link} target="_blank" rel="noopener noreferrer">
        Open {step.tool}
      </a>
    )
  }
  return (
    <p className="plan__note">
      The link to {step.tool} is not saved in 1Stop yet. Ask {step.contact ?? 'the 1Stop admin'} for
      it.
    </p>
  )
}

function StepBody({ step }: { step: PlanStep }) {
  return (
    <>
      {step.do !== '' && <p>{step.do}</p>}
      {step.tool !== '' && <OpenTool step={step} />}
      {step.kind === 'prompt' && (
        <>
          <p>Open a new chat on claude.ai, attach the material and paste the prompt.</p>
          <p>Attach: {step.attach}</p>
          <CopyBox title="Prompt" text={step.prompt} button="Copy the prompt" />
        </>
      )}
      {step.result !== '' && <p>You get: {step.result}</p>}
      {step.evidence !== '' && step.tool !== '' && (
        <p className="plan__note">
          {step.tool_id !== null ? <Link to={`/tools/${step.tool_id}`}>{step.tool}</Link> : step.tool}{' '}
          says: &ldquo;{step.evidence}&rdquo;
        </p>
      )}
    </>
  )
}

function who(step: PlanStep): string {
  if (step.kind === 'tool') return `with ${step.tool}`
  if (step.kind === 'prompt') return 'with Claude'
  return 'by hand'
}

function OpenItem({ part }: { part: OpenPart }) {
  return (
    <div className="plan__open">
      <strong>Not solved yet: {part.need}</strong>
      <p>{part.why}</p>
      {part.request !== '' && (
        <CopyBox
          title={`Request for ${part.contact ?? 'the maintainer'}`}
          text={part.request}
          button="Copy the request"
        />
      )}
    </div>
  )
}

/** The agent's plan: steps with a tool, a prompt or by hand, and what stays open. */
export function PlanCard({ plan }: { plan: Plan }) {
  const attaches = plan.steps.some((s) => s.kind === 'prompt')
  return (
    <div className="plan">
      <p className="plan__goal">{plan.goal}</p>
      {plan.steps.length > 0 && !plan.uses_tools && (
        <p className="plan__note">No RankUno tool does this, so this plan works without one.</p>
      )}
      <ol className="plan__steps">
        {plan.steps.map((step, i) => (
          <li key={i} className="plan__step">
            <span className="plan__number" aria-hidden="true">
              {i + 1}
            </span>
            <div>
              <h3 className="plan__title">
                {step.title} <span className="plan__who">{who(step)}</span>
              </h3>
              <StepBody step={step} />
            </div>
          </li>
        ))}
      </ol>
      {plan.open.map((part, i) => (
        <OpenItem key={i} part={part} />
      ))}
      {(plan.doubts ?? []).length > 0 && (
        <div className="plan__open">
          <strong>Please check this before you start</strong>
          {(plan.doubts ?? []).map((doubt) => (
            <p key={doubt}>{doubt}</p>
          ))}
        </div>
      )}
      {attaches && (
        <p className="plan__note">
          Before you attach a file, check that it may be shared with Claude.
        </p>
      )}
    </div>
  )
}
