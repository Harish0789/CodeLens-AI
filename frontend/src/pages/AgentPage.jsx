// The agent console: pick a goal and a brain, then watch the agent plan, call
// tools, reason over what it observes, verify its fix and explain.
import { useEffect, useRef, useState } from 'react'
import { BadgeCheck, Bot, Bug, ChevronDown, ChevronRight, CircleCheck, CircleHelp, CircleStop, CircleX, ClipboardCopy, FlaskConical, Gauge, Lightbulb, LoaderCircle, Network, Play, ShieldAlert, Sparkles, Star, Wand2 } from 'lucide-react'
import { Card, Diff, Empty, Workspace, plural } from '../components/common.jsx'
import { StructureGallery, builtStructures } from '../components/DataView.jsx'
import { InputGate } from '../components/Console.jsx'
import Markdown, { Inline } from '../components/Markdown.jsx'
import { useApp } from '../store.jsx'

const GOALS = [
  { id: 'auto', label: 'Auto', icon: Sparkles, hint: 'The agent runs the program and decides: repair it if it is broken, explain it if it works.' },
  { id: 'explain', label: 'Explain', icon: Lightbulb, hint: 'A step-by-step explanation built from the real execution.' },
  { id: 'debug', label: 'Debug & Fix', icon: Bug, hint: 'Find the root cause, propose a fix and prove it by re-running.' },
  { id: 'optimize', label: 'Optimize', icon: Gauge, hint: 'Find what costs time, rewrite it, and keep the faster version only if it prints exactly the same.' },
  { id: 'ask', label: 'Ask', icon: CircleHelp, hint: 'Ask about a variable, a line, the output, the loops or the efficiency.' },
  { id: 'whatif', label: 'What-if', icon: FlaskConical, hint: 'Change a value, a line or the input and compare both runs.' },
]
const QUESTION_HINT = {
  ask: 'e.g.  Why is fact 120 at the end?   ·   What does line 4 do?   ·   How can I improve the time complexity?',
  whatif: 'e.g.  what if x = 100   ·   what if line 3 is x = x * i   ·   what if the input is 7',
}
const TOOL_LABEL = {
  analyze_code: 'Static analysis', run_program: 'Execute + trace', inspect_steps: 'Inspect steps',
  variable_history: 'Variable history', test_fix: 'Test candidate fix', compare_runs: 'Compare two runs',
  test_speedup: 'Test faster version',
}

function ToolCall({ call, result }) {
  const [open, setOpen] = useState(false)
  const verdict = ['test_fix', 'test_speedup'].includes(call.tool) && result ? (result.data?.passed ? 'pass' : 'fail') : ''
  const args = Object.entries(call.args || {}).filter(([, v]) => v !== '' && v != null)
  return (
    <div className="toolcall">
      <button onClick={() => setOpen(!open)} aria-expanded={open}>
        {open ? <ChevronDown size={15} /> : <ChevronRight size={15} />}
        <span className="tname">{call.tool}</span>
        <span className={`sum ${verdict}`}>{result ? result.summary : 'running…'}</span>
        {!result ? <LoaderCircle size={15} className="spin" /> : verdict === 'pass' ? <CircleCheck size={16} color="var(--green)" />
          : verdict === 'fail' ? <CircleX size={16} color="var(--red)" /> : null}
      </button>
      {open && (
        <>
          <div className="sect">Action · {TOOL_LABEL[call.tool] || 'tool'}{args.length ? ' · arguments' : ' · on the learner\u2019s program'}</div>
          {args.length === 0 && <pre>(no arguments)</pre>}
          {args.map(([name, value]) => <pre key={name}><b>{name}</b>{typeof value === 'string' && value.includes('\n') ? `:\n${value}` : `: ${typeof value === 'string' ? value : JSON.stringify(value)}`}</pre>)}
          {result && <><div className="sect">Observation</div><pre>{JSON.stringify(result.data, null, 2)}</pre></>}
        </>
      )}
    </div>
  )
}

function Timeline({ events, running }) {
  const results = new Map(events.filter((e) => e.type === 'tool_result').map((e) => [e.id, e]))
  const shown = events.filter((e) => e.type !== 'tool_result' && e.type !== 'plan')
  return (
    <div className="feed" aria-live="polite">
      {shown.map((event, i) => (
        <div key={i} className={`ev ${event.evidence ? 'evidence' : ''}`}>
          <span className={`role ${event.agent || ''}`}>{event.agent || 'Agent'}</span>
          <div className="body">
            {event.type === 'thought' && <span>{event.evidence && <b>Evidence: </b>}<Inline text={event.text} /></span>}
            {event.type === 'notice' && <div className="banner"><ShieldAlert size={16} />{event.text}</div>}
            {event.type === 'search' && <span><b>Search: </b><Inline text={event.text} /></span>}
            {event.type === 'inference' && (
              <div className="rule">
                <span className="rname">Rule fired · {event.rule}</span>
                <Inline text={event.text} />
                <div className="derived">⇒ {event.derived.join('  ·  ')}</div>
              </div>
            )}
            {event.type === 'tool_call' && <ToolCall call={event} result={results.get(event.id)} />}
          </div>
        </div>
      ))}
      {running && <div className="ev"><span className="role"><LoaderCircle size={12} className="spin" />working</span><div className="body muted">The agent is thinking…</div></div>}
    </div>
  )
}

function Plan({ plan, events, done }) {
  const reached = events.reduce((max, e) => (typeof e.step === 'number' ? Math.max(max, e.step) : max), 0)
  return (
    <ol className="plan">
      {plan.steps.map((text, i) => {
        const state = done || i < reached ? 'done' : i === reached ? 'now' : ''
        return <li key={i} className={state}><span className="num">{state === 'done' ? '✓' : i + 1}</span>{text}</li>
      })}
    </ol>
  )
}

function FixCard({ fix }) {
  const { applyFix, run, setPage, code } = useApp()
  const [copied, setCopied] = useState(false)
  const applied = code.trim() === fix.code.trim()
  const copy = async () => {
    try { await navigator.clipboard.writeText(fix.code); setCopied(true); setTimeout(() => setCopied(false), 1400) } catch { /* ignore */ }
  }
  return (
    <div className={`fix-card ${fix.verified ? '' : 'unverified'}`}>
      <div className="row" style={{ justifyContent: 'space-between' }}>
        <h3>{fix.verified ? <BadgeCheck size={20} /> : <ShieldAlert size={20} />}{fix.verified ? 'Suggested Fix — verified by re-execution' : 'Candidate fix — not verified'}</h3>
        <div className="row">
          <button className="btn sm" onClick={copy}><ClipboardCopy size={14} />{copied ? 'Copied' : 'Copy code'}</button>
          <button className="btn sm green" disabled={applied} onClick={() => applyFix(fix.code)}><Wand2 size={14} />{applied ? 'Applied' : 'Apply fix'}</button>
        </div>
      </div>
      <Diff rows={fix.diff} />
      <p className="small">
        {fix.verified
          ? <>The agent ran this version locally: it <b>{fix.verdict}</b>.{fix.output?.trim() ? <> Output: <code className="mono">{fix.output.trim().split('\n').slice(-3).join(' ⏎ ')}</code></> : null}</>
          : <>When the agent ran this version it <b>{fix.verdict}</b>. Treat it as a partial fix.</>}
      </p>
      {applied && <div className="row" style={{ marginTop: 10 }}><button className="btn sm" onClick={async () => { await run(); setPage('Visualizer') }}><Play size={13} />Visualize the fixed program</button></div>}
    </div>
  )
}

// A faster version that passed the sandbox: what changed, and the measurements behind it.
function SpeedupCard({ speedup }) {
  const { applyFix, run, setPage, code } = useApp()
  const [copied, setCopied] = useState(false)
  const applied = code.trim() === speedup.code.trim()
  const { before, after } = speedup
  const fewer = before.lines - after.lines > Math.max(3, before.lines * 0.05)
  const copy = async () => {
    try { await navigator.clipboard.writeText(speedup.code); setCopied(true); setTimeout(() => setCopied(false), 1400) } catch { /* ignore */ }
  }
  return (
    <div className="fix-card speedup-card">
      <div className="row" style={{ justifyContent: 'space-between' }}>
        <h3><BadgeCheck size={20} />Faster version — same output, checked by running both</h3>
        <div className="row">
          <button className="btn sm" onClick={copy}><ClipboardCopy size={14} />{copied ? 'Copied' : 'Copy code'}</button>
          <button className="btn sm green" disabled={applied} onClick={() => applyFix(speedup.code)}><Wand2 size={14} />{applied ? 'In the editor' : 'Use this version'}</button>
        </div>
      </div>
      <div className="measures">
        {before.time !== after.time && <div><span>estimated time</span><b>{before.time} → {after.time}</b></div>}
        <div><span>lines executed</span><b>{before.lines.toLocaleString()} → {after.lines.toLocaleString()}</b></div>
        {before.calls > 0 && <div><span>function calls</span><b>{before.calls.toLocaleString()} → {after.calls.toLocaleString()}</b></div>}
        <div><span>output</span><b>identical</b></div>
      </div>
      {!fewer && <p className="small muted" style={{ margin: '0 0 10px' }}>On this small input both versions execute about the same number of lines; the saving is inside single operations and grows with the size of the data.</p>}
      <Diff rows={speedup.diff} />
      {applied && <div className="row" style={{ marginTop: 10 }}><button className="btn sm" onClick={async () => { await run(); setPage('Visualizer') }}><Play size={13} />Visualize the faster program</button></div>}
    </div>
  )
}

export default function AgentPage() {
  const app = useApp()
  const { goal, setGoal, question, setQuestion, brain, setBrain, expected, setExpected, agent, runAgent, stopAgent, rateAgent, health, language, trace, stale } = app
  const [showExpected, setShowExpected] = useState(false)
  const [base, setBase] = useState('https://api.openai.com/v1')
  const [model, setModel] = useState('')
  const [key, setKey] = useState('')
  const personal = brain === 'personal'
  const complete = /^https:\/\/[a-z0-9.-]+(:\d+)?(\/[\w./-]*)?$/i.test(base.trim())
    && !base.trim().includes('/chat/completions') && model.trim() && key.trim()
  const bottom = useRef(null)
  const running = agent.status === 'running' || agent.status === 'preparing'
  const brains = health?.brains || []
  const active = GOALS.find((g) => g.id === goal)
  const needsQuestion = goal === 'ask' || goal === 'whatif'
  const final = agent.final

  useEffect(() => { if (expected.trim()) setShowExpected(true) }, [expected])
  useEffect(() => {
    if (running) bottom.current?.scrollIntoView({ block: 'nearest', behavior: 'smooth' })
  }, [agent.events.length, running])

  const stats = final?.stats
  // drawings of the lists and trees the explained program built (not for a program that was just repaired)
  const showsStructures = Boolean(final) && !final.fix && !stale && language === 'python' && trace?.final_vars
    && ['explain', 'ask', 'optimize'].includes(final.goal) && builtStructures(trace.final_vars).length > 0
  return (
    <Workspace hint={language === 'python' ? null : 'For this language the agent can run the code; deep reasoning needs an LLM brain'}>
      <Card title="AI Agent" icon={<Bot size={18} />}
        right={(
          <label className="row small muted" style={{ gap: 6 }}>Brain
            <select className="field" style={{ width: 'auto', padding: '5px 8px', fontWeight: 600 }} value={brain} disabled={running} onChange={(e) => { setKey(''); setBrain(e.target.value) }} aria-label="Agent brain">
              <option value="auto">Auto{health ? ` (${brains.find((b) => b.id === health.default_brain)?.label})` : ''}</option>
              <option value="personal">My API</option>
              {brains.map((b) => <option key={b.id} value={b.id} disabled={!b.available}>{b.label}{b.available ? '' : ' — not set up'}</option>)}
            </select>
          </label>
        )}>
        {personal && (
          <fieldset className="personal-api" disabled={running}>
            <legend>My API · OpenAI-compatible chat</legend>
            <label>HTTPS base URL
              <input type="url" className="field" value={base} spellCheck={false} maxLength={500}
                onChange={(e) => { setBase(e.target.value); setKey('') }} />
            </label>
            <label>Model ID
              <input className="field" value={model} placeholder="Model from your provider" maxLength={150}
                spellCheck={false} onChange={(e) => setModel(e.target.value)} />
            </label>
            <label>API key
              <input className="field" type="password" value={key} autoComplete="off" maxLength={4096}
                placeholder="Cleared when you leave this page" onChange={(e) => setKey(e.target.value)} />
            </label>
            <div className="row"><button className="btn sm" onClick={() => setKey('')} disabled={!key}>Clear key</button></div>
            <div className="small muted">Use a trusted provider. CodeLens adds /chat/completions to the base URL.
              Sending shares your key, main file, input, expected output and question with that provider. Charges may apply.
              Suggestions are untested. CodeLens keeps your key in memory only.</div>
          </fieldset>
        )}
        <div className="goals" role="radiogroup" aria-label="Goal">
          {GOALS.map(({ id, label, icon: Icon }) => (
            <button key={id} role="radio" aria-checked={goal === id} className={`goal ${goal === id ? 'on' : ''}`} onClick={() => setGoal(id)}><Icon size={15} />{label}</button>
          ))}
        </div>
        <p className="muted small" style={{ margin: '10px 0 14px' }}>{active.hint}</p>
        {needsQuestion && (
          <div style={{ marginBottom: 12 }}>
            <label className="lbl" htmlFor="agent-question">{goal === 'ask' ? 'Your question' : 'The change to try'}</label>
            <input id="agent-question" className="field" value={question} placeholder={QUESTION_HINT[goal]}
              onChange={(e) => setQuestion(e.target.value)} onKeyDown={(e) => { if (!personal && e.key === 'Enter' && question.trim()) runAgent() }} />
          </div>
        )}
        {(goal === 'debug' || goal === 'auto') && (
          <div style={{ marginBottom: 12 }}>
            <button className="btn sm" onClick={() => setShowExpected(!showExpected)} aria-expanded={showExpected}>
              {showExpected ? <ChevronDown size={14} /> : <ChevronRight size={14} />}Expected output (for wrong-answer bugs)
            </button>
            {showExpected && (
              <textarea className="field mono" rows={2} style={{ marginTop: 8 }} value={expected} spellCheck={false}
                placeholder="What the program should print. With this the agent can search for logic errors that do not crash."
                onChange={(e) => setExpected(e.target.value)} aria-label="Expected output" />
            )}
          </div>
        )}
        <div className="row">
          {running
            ? <button className="btn" onClick={stopAgent}><CircleStop size={16} />Stop</button>
            : <button className="btn primary" onClick={() => runAgent(personal ? { base, model, key } : undefined)}
                disabled={(needsQuestion && !question.trim()) || (personal && !complete)}>
                <Play size={15} fill="currentColor" />{personal ? 'Send to my API' : 'Run agent'}</button>}
          {agent.start && <span className="chip gray">{agent.start.brain_label}</span>}
          {brains.find((b) => b.id === brain && !b.available) && <span className="muted small">{brains.find((b) => b.id === brain).detail}</span>}
        </div>
      </Card>

      {agent.status === 'preparing' && (
        <InputGate>Before the agent starts it needs the same input you would give the program. Answer here and the agent continues by itself.</InputGate>
      )}
      {!personal && agent.status === 'idle' && (
        <Card className="soft">
          <Empty icon={<Bot size={30} />}>
            The agent works in a loop: it <b>perceives</b> (analysis + a real run), <b>reasons</b> about the evidence,
            <b> acts</b> with tools, <b>verifies</b> any fix by re-executing it, and only then <b>explains</b>.
            Every step appears here as it happens.
          </Empty>
        </Card>
      )}

      {agent.plan && (
        <Card title="Plan" right={<span className="chip gray">goal: {agent.plan.goal}</span>}>
          <Plan plan={agent.plan} events={agent.events} done={agent.status === 'done'} />
        </Card>
      )}

      {agent.status !== 'idle' && (agent.events.length > 0 || running) && (
        <Card title="Agent trace" right={<span className="muted small">{plural(agent.events.filter((e) => e.type === 'tool_call').length, 'tool call')}</span>}>
          <Timeline events={agent.events} running={running} />
          <div ref={bottom} />
        </Card>
      )}

      {agent.status === 'error' && <div className="banner red"><ShieldAlert size={16} />{agent.error}</div>}
      {agent.status === 'stopped' && <div className="banner">Stopped before the agent finished.</div>}

      {final && (
        <>
          {final.brain === 'personal' && <div className="banner">API advice only. Review suggested code before running it.</div>}
          {final.fix && <FixCard fix={final.fix} />}
          {final.optimization?.verified && <SpeedupCard speedup={final.optimization} />}
          <Card title={final.goal === 'explain' ? 'Code Explanation' : final.goal === 'whatif' ? 'What-if result' : final.goal === 'ask' ? 'Answer' : final.goal === 'optimize' ? 'Making it faster' : 'Diagnosis'} icon={<Lightbulb size={18} />}>
            <Markdown text={final.answer} />
          </Card>
          {showsStructures && (
            <Card title="Data structures in this run" icon={<Network size={18} />}
              right={<span className="muted small">as they were when the program finished</span>}>
              <StructureGallery vars={trace.final_vars} />
            </Card>
          )}
          <Card className="soft">
            <div className="stats">
              <span className="chip gray">{final.brain_label}</span>
              <span className="chip gray">{plural(stats.tool_calls, 'tool call')}</span>
              <span className="chip gray">{plural(stats.executions, 'local run')}</span>
              {stats.rules_fired > 0 && <span className="chip gray">{plural(stats.rules_fired, 'rule')} fired</span>}
              {stats.candidates_searched > 0 && <span className="chip gray">{stats.candidates_searched} variants searched</span>}
              {stats.rounds > 1 && <span className="chip gray">{stats.rounds} rounds</span>}
              {stats.output_tokens > 0 && <span className="chip gray">{stats.input_tokens + stats.output_tokens} tokens</span>}
              <span className="chip gray">{(final.duration_ms / 1000).toFixed(1)} s</span>
            </div>
            <div className="row" style={{ marginTop: 14 }}>
              <span className="small" id="rate-label">Was this helpful?</span>
              <span className="stars" role="radiogroup" aria-labelledby="rate-label">
                {[1, 2, 3, 4, 5].map((n) => (
                  <button key={n} role="radio" aria-checked={agent.rated === n} aria-label={`${n} of 5`} className={n <= agent.rated ? 'on' : ''} onClick={() => rateAgent(n)}>
                    <Star size={20} fill={n <= agent.rated ? 'currentColor' : 'none'} />
                  </button>
                ))}
              </span>
              {agent.rated > 0 && <span className="muted small">Thanks — recorded for the usefulness metric.</span>}
            </div>
          </Card>
        </>
      )}
    </Workspace>
  )
}
