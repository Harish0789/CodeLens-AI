// Step-through visualizer: execution controls, variables tracker, and views
// of the data structures, call stack, control flow and output at each step.
import { useEffect, useMemo, useState } from 'react'
import { Bot, Boxes, ChevronFirst, ChevronLast, ChevronLeft, ChevronRight, Eye, GitBranch, Layers, Pause, Play, SquareTerminal, TriangleAlert } from 'lucide-react'
import { Card, Empty, Workspace } from '../components/common.jsx'
import { Structure, arrange, describe, isStructure } from '../components/DataView.jsx'
import FlowChart from '../components/FlowChart.jsx'
import { Inline } from '../components/Markdown.jsx'
import { Console, InputGate } from '../components/Console.jsx'
import { LANGS, useApp } from '../store.jsx'

const SPEEDS = [['Slow', 1400], ['Normal', 750], ['Fast', 300], ['Very fast', 90]]
const HIDDEN = new Set(['function', 'class', 'module'])
const visible = (locals) => Object.entries(locals || {}).filter(([, v]) => !HIDDEN.has(v.t))

function VariablesTable({ frame, changes }) {
  const rows = visible(frame.locals)
  if (!rows.length) return <p className="muted small">No variables yet.</p>
  return (
    <table className="vars">
      <thead><tr><th>Variable</th><th>Value</th><th>Type</th></tr></thead>
      <tbody>
        {rows.map(([name, value]) => {
          const change = changes.get(`${frame.id}:${name}`)
          return (
            <tr key={name} className={change ? 'changed' : ''}>
              <td className="name">{name}</td>
              <td className="value">
                {change?.kind === 'upd' && <span className="was">{change.before}</span>}
                {value.r}
              </td>
              <td className="type">{value.t === 'object' ? value.cls : value.t}{change?.kind === 'new' ? ' · new' : ''}</td>
            </tr>
          )
        })}
      </tbody>
    </table>
  )
}

function DepthChart({ steps, at }) {
  const max = Math.max(1, ...steps.map((s) => s.depth))
  const w = 600
  const h = 70
  const x = (i) => (steps.length > 1 ? (i / (steps.length - 1)) * w : 0)
  const y = (d) => h - 8 - (d / max) * (h - 18)
  const path = steps.map((s, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)} ${y(s.depth).toFixed(1)}`).join(' ')
  return (
    <svg className="spark" viewBox={`0 0 ${w} ${h}`} preserveAspectRatio="none" role="img" aria-label="Call-stack depth over time">
      <path d={`${path} L${w} ${h} L0 ${h} Z`} fill="var(--accent-soft)" />
      <path d={path} fill="none" stroke="var(--accent)" strokeWidth="2" vectorEffect="non-scaling-stroke" />
      <line x1={x(at)} x2={x(at)} y1="0" y2={h} stroke="var(--text)" strokeWidth="1.5" vectorEffect="non-scaling-stroke" />
    </svg>
  )
}

export default function VisualizerPage() {
  const { trace, stale, running, run, step, setStep, language, traced, setPage, setGoal, code } = useApp()
  const [playing, setPlaying] = useState(false)
  const [speed, setSpeed] = useState(750)
  const [tab, setTab] = useState('structures')
  const [unfolded, setUnfolded] = useState(false)   // variables of the functions that are waiting
  const steps = trace?.steps || []
  const index = Math.min(step, Math.max(steps.length - 1, 0))
  const cur = steps[index]
  const prev = index > 0 ? steps[index - 1] : null

  useEffect(() => {
    if (!playing) return undefined
    if (index >= steps.length - 1) { setPlaying(false); return undefined }
    const timer = setTimeout(() => setStep(index + 1), speed)
    return () => clearTimeout(timer)
  }, [playing, index, steps.length, speed, setStep])

  useEffect(() => { setPlaying(false) }, [trace])

  useEffect(() => {
    const onKey = (e) => {
      if (!steps.length || e.target.closest?.('.monaco-editor, textarea, input, select')) return
      if (e.key === 'ArrowRight') { setStep(Math.min(index + 1, steps.length - 1)); e.preventDefault() }
      if (e.key === 'ArrowLeft') { setStep(Math.max(index - 1, 0)); e.preventDefault() }
      if (e.key === ' ') { setPlaying((p) => !p); e.preventDefault() }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [index, steps.length, setStep])

  // lists that the program uses as a heap are also drawn as the tree they represent
  const heaps = useMemo(() => new Set([...code.matchAll(/heap(?:push|pop|ify|replace|pushpop)\(\s*([A-Za-z_]\w*)/g)].map((m) => m[1])), [code])
  const lively = useMemo(() => new Set(steps.flatMap((s) => s.changes.filter((c) => c.kind === 'upd').map((c) => c.name))), [steps])
  const changes = useMemo(() => new Map((cur?.changes || []).map((c) => [`${c.fid}:${c.name}`, c])), [cur])
  // C, C++ and Java programs start in main(): the frame outside it only holds the global variables
  const hasMain = ['c', 'cpp', 'java'].includes(language)
  const isGlobals = (frame) => hasMain && frame.func === '<module>'
  const frames = useMemo(() => {
    const list = [...(cur?.stack || [])].reverse()
    return hasMain ? list.filter((f) => f.func !== '<module>' || Object.keys(f.locals || {}).length > 0) : list
  }, [cur, hasMain])
  const waiting = frames.filter((f) => !f.elided && f.id !== cur?.fid && !isGlobals(f)).length
  const prevLocals = useMemo(() => {
    const map = new Map()
    for (const frame of prev?.stack || []) if (frame.locals) map.set(frame.id, frame.locals)
    return map
  }, [prev])

  const start = async () => { const result = await run(); if (result) setStep(0) }
  const highlight = cur && !stale ? { line: cur.line, kind: cur.event === 'exception' ? 'error' : 'exec' } : null

  if (!traced) {
    return (
      <Workspace>
        <Card><Empty icon={<Eye size={30} />}>{LANGS[language].label} cannot be traced step by step on this computer (its debugger was not found). You can still run the program in the Editor and ask the agent about it.</Empty></Card>
      </Workspace>
    )
  }
  if (!cur) {
    return (
      <Workspace onRun={start}>
        <Card title="Execution Controls">
          <Empty icon={<Play size={30} />}
            action={<button className="btn primary" onClick={start} disabled={running}><Play size={15} fill="currentColor" />{running ? 'Tracing…' : 'Run and trace'}</button>}>
            {trace?.error
              ? <>The program could not be traced: <b>{trace.error.type}</b>{trace.error.line ? ` on line ${trace.error.line}` : ''} — {trace.error.message}</>
              : 'Run the program to record every step of its execution.'}
          </Empty>
          {trace?.error && <div className="row" style={{ justifyContent: 'center' }}><button className="btn" onClick={() => { setGoal('debug'); setPage('AI Agent') }}><Bot size={16} />Ask the agent to fix it</button></div>}
        </Card>
      </Workspace>
    )
  }

  const arranged = arrange(frames.filter((f) => f.locals).flatMap((frame) =>
    visible(frame.locals).filter(([, v]) => isStructure(v)).map(([name, value]) => ({ frame, name, value }))))
  const { pointers } = arranged
  // structures the program keeps changing come first; data that is only read (the input graph) goes last
  const structures = [...arranged.shown].sort((a, b) => Number(!lively.has(a.name)) - Number(!lively.has(b.name)))
  const last = index === steps.length - 1
  // the line rewritten with its real values, unless that is just the line itself
  const squash = (text) => (text || '').replace(/[\s'"()]/g, '')
  const worked = cur.calc && squash(cur.calc) !== squash(code.split('\n')[cur.line - 1]) ? cur.calc : null
  const where = `Step ${index + 1} · line ${cur.line}${cur.func !== '<module>' ? ` · in ${cur.func}()` : ''}`

  return (
    <Workspace highlight={highlight} onRun={start}>
      <InputGate>The program is asking for input. Answer here; the steps recorded so far are below.</InputGate>
      {stale && <div className="banner"><TriangleAlert size={16} />The code or input changed after this trace was recorded. Press Run to trace the new version.</div>}
      {/* The player stays pinned to the top of the page, so the step can be changed while looking
          at the variables or the data structures further down. */}
      <section className="player" aria-label="Execution controls">
        <div className="player-row">
          <div className="controls">
            <button className="ctl" onClick={() => setStep(0)} disabled={index === 0} title="First step" aria-label="First step"><ChevronFirst size={18} /></button>
            <button className="ctl" onClick={() => setStep(index - 1)} disabled={index === 0} title="Step back (←)" aria-label="Step back"><ChevronLeft size={18} /></button>
            <button className="ctl play" onClick={() => { if (last) setStep(0); setPlaying(!playing) }} title="Play / pause (space)" aria-label={playing ? 'Pause' : 'Play'}>
              {playing ? <Pause size={19} fill="currentColor" /> : <Play size={19} fill="currentColor" />}
            </button>
            <button className="ctl" onClick={() => setStep(index + 1)} disabled={last} title="Step forward (→)" aria-label="Step forward"><ChevronRight size={18} /></button>
            <button className="ctl" onClick={() => setStep(steps.length - 1)} disabled={last} title="Last step" aria-label="Last step"><ChevronLast size={18} /></button>
          </div>
          <span style={{ flex: 1 }} />
          <span className="chip">Step {index + 1} of {steps.length}</span>
          <select className="field speed" value={speed} onChange={(e) => setSpeed(Number(e.target.value))} aria-label="Playback speed" title="Playback speed">
            {SPEEDS.map(([label, ms]) => <option key={ms} value={ms}>{label}</option>)}
          </select>
        </div>
        <input type="range" className="scrub" min={0} max={steps.length - 1} value={index} aria-label="Execution position"
          onChange={(e) => { setPlaying(false); setStep(Number(e.target.value)) }} />
        <div className={`step-note ${cur.event === 'exception' ? 'error' : ''}`} aria-live="polite">
          <span className="where">{where}<span className="keys" title="These keys work anywhere on the page">← → step · space plays</span></span>
          {worked && <code className="calc">{worked}</code>}
          <Inline text={cur.note} />
        </div>
      </section>
      {last && !['ok', 'needs_input'].includes(trace.status) && (
        <div className="banner red">
          <TriangleAlert size={16} />
          <div>
            <b>{trace.error?.type}</b>: {trace.error?.friendly || trace.error?.message}
            <div style={{ marginTop: 8 }}><button className="btn sm" onClick={() => { setGoal('debug'); setPage('AI Agent') }}><Bot size={14} />Ask the agent to find the cause</button></div>
          </div>
        </div>
      )}

      <Card title="Variables Tracker" right={cur.changes.filter((c) => c.kind !== 'param').length > 0 && <span className="chip">{cur.changes.filter((c) => c.kind !== 'param').length} changed</span>}>
        {frames.map((frame, i) => (frame.elided ? (
          (unfolded && <p key={`gap${i}`} className="muted small" style={{ margin: '10px 0' }}>… {frame.elided} more frames of the same call chain …</p>)
        ) : (
          // only the running function is open; the ones waiting for it are one click away
          <div key={frame.id}>
            {frames.length > 1 && (
              <div className="frame-title">
                <Layers size={14} />{isGlobals(frame) ? (language === 'java' ? 'static fields' : 'global variables') : frame.func === '<module>' ? 'main program' : `${frame.func}()`}
                {!isGlobals(frame) && <span className="muted" style={{ fontWeight: 400 }}>line {frame.line}</span>}
                {isGlobals(frame) ? <span className="muted" style={{ fontWeight: 400 }}>· every function can use these</span>
                  : frame.id === cur.fid ? <span className="chip">running</span>
                    : !unfolded && <span className="muted" style={{ fontWeight: 400 }}>· {visible(frame.locals).length} variables, waiting</span>}
              </div>
            )}
            {(frame.id === cur.fid || unfolded || frames.length === 1 || isGlobals(frame)) && <VariablesTable frame={frame} changes={changes} />}
          </div>
        )))}
        {waiting > 0 && (
          <button className="btn sm" style={{ marginTop: 10 }} onClick={() => setUnfolded(!unfolded)} aria-expanded={unfolded}>
            {unfolded ? 'Hide the waiting functions' : `Show the variables of the ${waiting} waiting function${waiting === 1 ? '' : 's'}`}
          </button>
        )}
        {cur.event === 'return' && cur.ret && <p className="small" style={{ marginTop: 12 }}>Return value: <code className="mono">{cur.ret.r}</code></p>}
      </Card>

      <Card>
        <div className="seg" style={{ marginBottom: 14 }} role="tablist">
          {[['structures', Boxes, 'Data structures'], ['stack', Layers, 'Call stack'], ['flow', GitBranch, 'Flowchart'], ['output', SquareTerminal, 'Output']].map(([id, Icon, label]) => (
            <button key={id} role="tab" aria-selected={tab === id} className={tab === id ? 'on' : ''} onClick={() => setTab(id)}><Icon size={14} />{label}</button>
          ))}
        </div>
        {tab === 'structures' && (structures.length ? structures.map(({ frame, name, value }) => (
          <div key={`${frame.id}:${name}`} className="ds">
            <div className="ds-name">{name}<span>{describe(value, { heap: heaps.has(name), learned: trace.learned })}{frame.func !== '<module>' ? ` · in ${frame.func}()` : ''}</span></div>
            <Structure value={value} prev={prevLocals.get(frame.id)?.[name]} heap={heaps.has(name)} pointers={pointers} learned={trace.learned} />
          </div>
        )) : <Empty icon={<Boxes size={26} />}>No lists, dictionaries or objects exist at this step.</Empty>)}
        {tab === 'stack' && (
          <>
            {frames.map((frame, i) => (frame.elided ? <p key={`e${i}`} className="muted small">… {frame.elided} more frames …</p> : (
              <div key={frame.id} className={`stack-frame ${i === 0 ? 'top' : ''}`}>
                <div className="fn">{isGlobals(frame) ? (language === 'java' ? 'static fields' : 'global variables') : frame.func === '<module>' ? 'main program' : `${frame.func}()`}<span className="muted" style={{ fontWeight: 400 }}>{isGlobals(frame) ? '' : `line ${frame.line}`}</span></div>
                <div className="locals">{visible(frame.locals).map(([n, v]) => `${n} = ${v.r}`).join('   ') || 'no variables'}</div>
              </div>
            )))}
            <p className="muted small" style={{ margin: '14px 0 6px' }}>Call-stack depth across the whole run (max {trace.stats.max_depth})</p>
            <DepthChart steps={steps} at={index} />
          </>
        )}
        {tab === 'flow' && <FlowChart line={stale ? null : cur.line} />}
        {tab === 'output' && <Console upTo={cur.out} />}
      </Card>
    </Workspace>
  )
}
