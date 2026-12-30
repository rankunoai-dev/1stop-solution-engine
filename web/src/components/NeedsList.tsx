import type { NeedResult, NeedStatus } from '../api/types'

const LABEL: Record<NeedStatus, string> = {
  covered: 'Ready',
  prompt: 'Add with a prompt',
  too_big: 'Needs a developer',
  none: 'No tool',
}

interface Props {
  needs: NeedResult[]
  goal: string | null
  limits: string[]
}

/** What 1Stop understood, and for every need how far our tools get. */
export function NeedsList({ needs, goal, limits }: Props) {
  if (needs.length === 0) return null
  return (
    <section className="needs" aria-label="What 1Stop understood">
      <h3>What 1Stop understood</h3>
      {goal !== null && <p>{goal}</p>}
      <ul className="needs__list">
        {needs.map((need) => (
          <li key={need.text} className={`needs__item needs__item--${need.status}`}>
            <div className="needs__row">
              <span className="needs__text">{need.text}</span>
              <span className="needs__status">{LABEL[need.status]}</span>
            </div>
            {need.evidence !== null && need.tool_name !== null && (
              <p className="needs__proof">
                {need.tool_name} says: “{need.evidence}”
              </p>
            )}
            {need.reason !== null && <p className="needs__how">{need.reason}</p>}
            {need.how !== null && <p className="needs__how">{need.how}</p>}
          </li>
        ))}
      </ul>
      {limits.length > 0 && <p className="needs__limits">You also said: {limits.join('; ')}</p>}
    </section>
  )
}
