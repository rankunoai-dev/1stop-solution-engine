import { useEffect, useState } from 'react'

interface Props {
  text: string
  label: string
  className?: string
}

export function CopyButton({ text, label, className = 'btn btn--sm btn--secondary' }: Props) {
  const [state, setState] = useState<'idle' | 'copied' | 'failed'>('idle')

  useEffect(() => {
    if (state === 'idle') return
    const timer = setTimeout(() => setState('idle'), 2500)
    return () => clearTimeout(timer)
  }, [state])

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text)
      setState('copied')
    } catch {
      setState('failed')
    }
  }

  return (
    <button type="button" className={className} onClick={() => { void copy() }}>
      <span aria-live="polite">
        {state === 'copied' ? 'Copied' : state === 'failed' ? 'Select the text to copy it' : label}
      </span>
    </button>
  )
}
