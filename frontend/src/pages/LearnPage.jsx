// Learning / Evaluation module: a tracing quiz generated from the learner's
// own program, and the measurements collected while the tool is used.
import { useCallback, useEffect, useRef, useState } from 'react'
import { BrainCircuit, ChartNoAxesColumn, CircleCheck, CircleX, GraduationCap, RefreshCw, Trash2, Trophy } from 'lucide-react'
import { api } from '../api.js'
import { Card, Empty, Workspace } from '../components/common.jsx'
import { InputGate } from '../components/Console.jsx'
import { Inline } from '../components/Markdown.jsx'
import { useApp } from '../store.jsx'

const show = (value, suffix = '') => (value == null ? '—' : `${value}${suffix}`)

// The agent's knowledge base: the cards it was built with and the ones it has learned since.
function Knowledge() {
  const { dropLearned } = useApp()
  const [data, setData] = useState(null)
  const load = useCallback(() => api.knowledge().then(setData).catch(() => {}), [])
  useEffect(() => { load() }, [load])
  if (!data) return <p className="muted small">The knowledge base appears once the backend is running.</p>
  const forget = async (id) => { await api.forget(id).catch(() => {}); dropLearned(id); load() }
  return (
    <>
      <p className="small" style={{ lineHeight: 1.6 }}>
        <b>{data.built_in.length} built-in cards</b> <span className="muted">(written by hand)</span>: {data.built_in.join(' · ')}
      </p>
      <p className="small" style={{ margin: '12px 0 8px', lineHeight: 1.6 }}>
        <b>{data.learned.length} learned</b> <span className="muted">— structures no rule could name. A language model was asked once, its answer was compared with the run, and the card was kept. From then on the rule-based agent recognises them without any model.</span>
      </p>
      {data.learned.length === 0 && (
        <p className="muted small">Nothing learned yet. Open a program that uses its own class (a stack, a queue…) on the Study Sheet page and press “Ask … what it is”.
          {data.teacher ? ` The teacher would be ${data.teacher}.` : ' No language model is set up at the moment.'}</p>
      )}
      {data.learned.map((card) => (
        <div key={card.id} className="learned-card">
          <div className="row" style={{ justifyContent: 'space-between', flexWrap: 'nowrap' }}>
            <span><b>{card.name}</b> <span className="muted small">— from the class <code>{card.signature?.cls}</code>, drawn as a {card.view}; taught by {card.taught_by} on {card.learned_at}</span></span>
            <button className="btn sm" onClick={() => forget(card.id)} title="Remove this card from the agent's knowledge"><Trash2 size={13} />Forget</button>
          </div>
          <p className="small" style={{ marginTop: 6 }}>{card.idea}</p>
          <p className="muted small" style={{ marginTop: 4 }}>
            {(card.checks || []).map((c) => `${c.result === 'unseen' ? 'not seen' : c.result}: ${c.claim}`).join(' · ')}
          </p>
        </div>
      ))}
    </>
  )
}

function Metrics({ data }) {
  if (!data) return <p className="muted small">Metrics appear once the backend is running.</p>
  const { agent, quiz, programs } = data
  const top = Math.max(1, ...programs.errors.map((e) => e.count))
  return (
    <>
      <div className="kpis">
        <div className="kpi"><div className="v">{show(quiz.tracing_accuracy, '%')}</div><div className="l">Tracing accuracy</div><div className="s">{quiz.correct}/{quiz.questions} quiz answers</div></div>
        <div className="kpi"><div className="v">{show(quiz.avg_seconds_per_question, ' s')}</div><div className="l">Time to answer a tracing question</div><div className="s">{quiz.attempts} quiz attempt(s)</div></div>
        <div className="kpi"><div className="v">{show(agent.debugging_success, '%')}</div><div className="l">Debugging success</div><div className="s">{agent.fixed}/{agent.faulty} faulty programs fixed and verified</div></div>
        <div className="kpi"><div className="v">{agent.usefulness == null ? '—' : `${agent.usefulness} / 5`}</div><div className="l">Usefulness of AI answers</div><div className="s">{agent.ratings} rating(s)</div></div>
        <div className="kpi"><div className="v">{programs.runs}</div><div className="l">Programs run</div><div className="s">{programs.failed} ended with an error</div></div>
        <div className="kpi"><div className="v">{agent.runs}</div><div className="l">Agent runs</div><div className="s">avg {(agent.avg_duration_ms / 1000).toFixed(1)} s · {agent.avg_tool_calls} tool calls</div></div>
      </div>
      {programs.errors.length > 0 && (
        <div style={{ marginTop: 18 }}>
          <p className="lbl" style={{ fontSize: 12, fontWeight: 700, letterSpacing: '0.04em', textTransform: 'uppercase', color: 'var(--muted)', marginBottom: 6 }}>Errors met most often</p>
          {programs.errors.map((e) => (
            <div key={e.type} className="barrow">
              <span className="mono">{e.type}</span>
              <span className="track"><i style={{ width: `${(100 * e.count) / top}%` }} /></span>
              <span className="muted">{e.count}×</span>
            </div>
          ))}
        </div>
      )}
      {agent.by_brain.length > 0 && (
        <p className="muted small" style={{ marginTop: 14 }}>
          By brain: {agent.by_brain.map((b) => `${b.brain} — ${b.runs} run(s)${b.faulty ? `, ${b.fixed}/${b.faulty} fixed` : ''}`).join('  ·  ')}
        </p>
      )}
    </>
  )
}

export default function LearnPage() {
  const { code, language, traced, showLine, ensureRun, project } = useApp()
  const [quiz, setQuiz] = useState(null)
  const [picked, setPicked] = useState({})
  const [result, setResult] = useState(null)
  const [busy, setBusy] = useState(false)
  const [problem, setProblem] = useState('')
  const [metrics, setMetrics] = useState(null)
  const startedAt = useRef(0)

  const loadMetrics = useCallback(() => { api.metrics().then(setMetrics).catch(() => {}) }, [])
  useEffect(() => { loadMetrics() }, [loadMetrics])

  const generate = async () => {
    setBusy(true)
    setProblem('')
    setResult(null)
    setPicked({})
    try {
      const ready = traced ? await ensureRun() : { stdin: '', seed: null }
      if (!ready) return
      const next = await api.quiz({ code, language, ...project, stdin: ready.stdin, seed: ready.seed })
      setQuiz(next)
      startedAt.current = performance.now()
      if (!next.quiz_id) setProblem(next.reason)
    } catch (err) {
      setProblem(`Could not build a quiz: ${err.message}`)
    } finally {
      setBusy(false)
    }
  }

  const submit = async () => {
    setBusy(true)
    try {
      const graded = await api.submitQuiz({ quiz_id: quiz.quiz_id, answers: picked, duration_ms: performance.now() - startedAt.current })
      setResult(graded)
      loadMetrics()
    } catch (err) {
      setProblem(err.message)
    } finally {
      setBusy(false)
    }
  }

  const questions = quiz?.quiz_id ? quiz.questions : []
  const answered = questions.filter((q) => picked[q.id] != null).length
  return (
    <Workspace hint="Questions are generated from the trace of the program on the left">
      <InputGate>The quiz is about a real run, so the program needs its input first. Answer here.</InputGate>
      <Card title="Predict the execution" icon={<GraduationCap size={18} />}
        right={<button className="btn sm" onClick={generate} disabled={busy}><RefreshCw size={14} className={busy ? 'spin' : ''} />{quiz ? 'New quiz' : 'Generate quiz'}</button>}>
        {!quiz && !problem && (
          <Empty icon={<GraduationCap size={30} />}>
            Trace the program in your head first. The quiz then asks what really happens — final values, loop counts,
            values in the middle of the run — and checks your answers against the recorded execution.
          </Empty>
        )}
        {problem && <div className="banner">{problem}</div>}
        {questions.map((q, n) => {
          const graded = result?.results.find((r) => r.id === q.id)
          return (
            <div key={q.id} className="question">
              <div className="q">
                {n + 1}. <span className="md" style={{ display: 'inline', fontSize: 'inherit' }}><Inline text={q.prompt} /></span>
                {q.line && <button className="chip gray" style={{ marginLeft: 8 }} onClick={() => showLine(q.line)}>line {q.line}</button>}
              </div>
              <div className="options" role="radiogroup" aria-label={`Question ${n + 1}`}>
                {q.options.map((option, i) => {
                  const state = graded ? (i === graded.answer ? 'right' : i === graded.picked ? 'wrong' : '') : picked[q.id] === i ? 'picked' : ''
                  return (
                    <button key={i} role="radio" aria-checked={picked[q.id] === i} disabled={Boolean(result)} className={`option ${state}`}
                      onClick={() => setPicked((p) => ({ ...p, [q.id]: i }))}>{option}</button>
                  )
                })}
              </div>
              {graded && (
                <div className="why row" style={{ flexWrap: 'nowrap', alignItems: 'flex-start' }}>
                  {graded.correct ? <CircleCheck size={16} color="var(--green)" style={{ flex: 'none', marginTop: 2 }} /> : <CircleX size={16} color="var(--red)" style={{ flex: 'none', marginTop: 2 }} />}
                  <span><Inline text={graded.why} /></span>
                </div>
              )}
            </div>
          )
        })}
        {questions.length > 0 && !result && (
          <div className="row" style={{ marginTop: 6 }}>
            <button className="btn primary" onClick={submit} disabled={busy || answered === 0}>Check my answers</button>
            <span className="muted small">{answered} of {questions.length} answered</span>
          </div>
        )}
        {result && (
          <div className="banner info" style={{ marginTop: 6 }}>
            <Trophy size={16} />
            <span><b>{result.correct} of {result.total} correct</b> in {result.seconds} s. {result.correct === result.total
              ? 'Your mental model matches the real execution.'
              : 'Open the Visualizer and step to the lines you missed to see where your prediction diverged.'}</span>
          </div>
        )}
      </Card>

      <Card title="What the agent knows" icon={<BrainCircuit size={18} />}>
        <Knowledge />
      </Card>
      <Card title="Learning & evaluation metrics" icon={<ChartNoAxesColumn size={18} />}
        right={<button className="btn sm" onClick={loadMetrics}><RefreshCw size={14} />Refresh</button>}>
        <Metrics data={metrics} />
      </Card>
    </Workspace>
  )
}
