import { Bot, Eye, PencilLine, TableProperties } from 'lucide-react'
import { Workspace } from '../components/common.jsx'
import { Console } from '../components/Console.jsx'
import { LANGS, useApp } from '../store.jsx'

export default function EditorPage() {
  const { stdin, setStdin, trace, stale, language, traced, setPage, setGoal, health, waitingForInput } = useApp()
  const python = language === 'python'
  const done = trace && !stale && !waitingForInput
  const failed = done && trace.status !== 'ok'
  const missing = health?.languages?.find((l) => l.id === language && !l.available)
  return (
    <Workspace hint={python ? 'Python: full tracing and agent support' : traced ? `${LANGS[language].label}: step-by-step tracing, visualizer and study sheet` : 'Run + agent support; no step-by-step tracing for this language here'}>
      {missing && <div className="banner">{missing.label} needs {missing.missing.join(', ')} installed on this computer.</div>}
      <Console />
      {done && (
        <div className="row">
          {traced && trace.steps.length > 0 && (
            <>
              <button className="btn" onClick={() => setPage('Visualizer')}><Eye size={16} />Step through this run ({trace.steps.length} steps)</button>
              <button className="btn" onClick={() => setPage('Study Sheet')}><TableProperties size={16} />Make a study sheet</button>
            </>
          )}
          <button className={`btn ${failed ? 'primary' : ''}`} onClick={() => { setGoal(failed ? 'debug' : 'explain'); setPage('AI Agent') }}>
            <Bot size={16} />{failed ? 'Ask the agent to find and fix this' : 'Ask the agent to explain it'}
          </button>
        </div>
      )}
      <section className="card soft">
        <div className="card-head">
          <span className="icon"><PencilLine size={17} /></span>
          <h3>Prepared input</h3>
          <span className="grow" />
          <span className="chip gray">optional</span>
        </div>
        <textarea className="field mono" rows={3} value={stdin} spellCheck={false} aria-label="Prepared input"
          placeholder={traced ? 'Leave empty: the program will ask you in the console, like a terminal.' : 'What the program reads from standard input, e.g. 5'}
          onChange={(e) => setStdin(e.target.value)} />
        <p className="muted small" style={{ marginTop: 8, lineHeight: 1.5 }}>
          {traced
            ? 'Lines written here are handed to the program first, in order, on every run. Anything it asks for beyond these, you type in the console.'
            : 'For this language all input has to be prepared here before running.'}
        </p>
      </section>
    </Workspace>
  )
}
