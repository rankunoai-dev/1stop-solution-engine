export interface GuideStep {
  text: string
  command: string | null
}
export interface RunGuide {
  steps: GuideStep[]
  youShouldSee: string | null
}

const ENDING = '**You should see:**'

/** Splits a run guide into its numbered steps, the commands and the last line. */
export function parseRunGuide(guide: string): RunGuide {
  const steps: GuideStep[] = []
  let youShouldSee: string | null = null
  for (const line of guide.split('\n')) {
    const numbered = /^\d+\.\s+(.*)$/.exec(line)
    const last = steps[steps.length - 1]
    if (numbered) {
      steps.push({ text: numbered[1] ?? '', command: null })
    } else if (line.startsWith(ENDING)) {
      youShouldSee = line.slice(ENDING.length).trim()
    } else if (line.trim() !== '' && last !== undefined) {
      if (/^\s{4,}/.test(line)) {
        last.command = last.command === null ? line.trim() : `${last.command}\n${line.trim()}`
      } else {
        last.text += ` ${line.trim()}`
      }
    }
  }
  return { steps, youShouldSee }
}
