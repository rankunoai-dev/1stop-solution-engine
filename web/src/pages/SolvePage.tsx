import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { useSearchParams } from 'react-router-dom'
import { NavBar } from '../components/NavBar'
import { SolveResult } from '../components/SolveResult'
import { api } from '../api/client'
import type { PromptCardResult, ToolRow } from '../api/types'

export function SolvePage() {
  const [searchParams] = useSearchParams()
  const [tools, setTools] = useState<ToolRow[]>([])
  const [toolId, setToolId] = useState(searchParams.get('tool') ?? '')
  const [problem, setProblem] = useState('')
  const [asked, setAsked] = useState(0)
  const [result, setResult] = useState<PromptCardResult | null>(null)
  const [working, setWorking] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const resultRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    // Without the list the page still works for "Any tool".
    api.listTools().then(setTools).catch(() => undefined)
  }, [])

  useEffect(() => {
    if (result !== null) resultRef.current?.focus()
  }, [result])

  const solve = async (event: FormEvent) => {
    event.preventDefault()
    const text = problem.trim()
    if (text === '' || working) return
    setWorking(true)
    setError(null)
    setResult(null)
    try {
      setResult(await api.solveProblem({ problem: text, ...(toolId !== '' && { tool_id: toolId }) }))
      setAsked((n) => n + 1)
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'The request did not go through. Try again.')
    } finally {
      setWorking(false)
    }
  }

  const searchable = tools.filter((t) => t.has_documents || t.id === toolId)

  return (
    <div className="page-shell">
      <NavBar />
      <main className="solve-page">
        <h1 className="tools-page__title">Solve a problem</h1>
        <p className="tools-page__subtitle">
          Say what you want to get done, in your own words. 1Stop checks whether our tools can do
          it, and if a small part is missing it writes a prompt that adds it.
        </p>
        <form className="solve-form" onSubmit={(e) => { void solve(e) }}>
          <label className="form-label" htmlFor="problem">What do you need to get done?</label>
          <textarea
            id="problem"
            className="form-input solve-form__text"
            rows={4}
            maxLength={4000}
            value={problem}
            placeholder="For example: clean up my CSV export and sort it by date"
            onChange={(e) => setProblem(e.target.value)}
          />
          <div className="solve-form__row">
            <label className="solve-form__tool">
              <span className="form-label">Look in</span>
              <select
                className="form-select"
                value={toolId}
                onChange={(e) => setToolId(e.target.value)}
              >
                <option value="">All tools</option>
                {searchable.map((t) => (
                  <option key={t.id} value={t.id}>{t.name}</option>
                ))}
              </select>
            </label>
            <button
              type="submit"
              className="btn btn--primary"
              disabled={working || problem.trim() === ''}
            >
              {working ? 'Finding a solution…' : 'Find a solution'}
            </button>
          </div>
        </form>

        <div role="status">
          {working && (
            <p className="tools-page__status">
              Reading your request and checking it against our tools. Writing a prompt card can take up to
              a minute.
            </p>
          )}
        </div>
        {error !== null && <p className="form-error" role="alert">{error}</p>}
        {result !== null && (
          <div ref={resultRef} tabIndex={-1} className="solve-page__result">
            <SolveResult key={asked} result={result} />
          </div>
        )}
      </main>
    </div>
  )
}
