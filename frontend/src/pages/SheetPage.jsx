// Study Sheet: one printable page that explains a program the way a teacher
// would on the board - the input, what each variable is for, a trace table
// with the working shown, the output, and what to remember. Everything on it
// is taken from the real execution of the program.
import { useCallback, useEffect, useRef, useState } from 'react'
import { BadgeCheck, Bot, BrainCircuit, CircleCheck, CircleHelp, CircleX, Code2, LoaderCircle, Printer, RefreshCw, TableProperties, TriangleAlert } from 'lucide-react'
import { api } from '../api.js'
import { Empty } from '../components/common.jsx'
import { InputGate } from '../components/Console.jsx'
import { LearnedView, Structure } from '../components/DataView.jsx'
import GraphDrawing, { asGraph } from '../components/GraphDrawing.jsx'
import TreeDrawing from '../components/TreeDrawing.jsx'
import { describeShape, innerShape, measure, shapeText, treeOf } from '../components/structures.js'
import { Inline } from '../components/Markdown.jsx'
import { LANGS, baseOf, useApp } from '../store.jsx'

const KEYWORDS = new Set(['def', 'return', 'if', 'elif', 'else', 'for', 'while', 'in', 'not', 'and', 'or', 'import', 'from',
  'as', 'class', 'break', 'continue', 'pass', 'None', 'True', 'False', 'is', 'lambda', 'try', 'except', 'finally', 'with',
  'global', 'nonlocal', 'del', 'assert', 'raise', 'yield'])
const TOKEN = /(#.*$)|("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')|(\b\d+(?:\.\d+)?\b)|([A-Za-z_]\w*)/g

function highlight(line) {
  const out = []
  let at = 0
  for (const m of line.matchAll(TOKEN)) {
    if (m.index > at) out.push(line.slice(at, m.index))
    const [text, comment, string, number, word] = m
    const after = line[m.index + text.length]
    const cls = comment ? 'cm' : string ? 'st' : number ? 'nu' : KEYWORDS.has(word) ? 'kw' : after === '(' ? 'fn' : null
    out.push(cls ? <span key={m.index} className={cls}>{text}</span> : text)
    at = m.index + text.length
  }
  if (at < line.length) out.push(line.slice(at))
  return out
}

function CodeListing({ code, mark }) {
  const lines = code.replace(/\n$/, '').split('\n')
  return (
    <pre className={`listing ${lines.length > 90 ? 'long' : ''}`}>
      {lines.map((line, i) => {
        // a line too long for the column wraps under its own indentation
        const hang = line.length - line.trimStart().length + 4
        return (
          <div key={i} className={i + 1 === mark ? 'marked' : ''}>
            <span className="no">{i + 1}</span>
            <span className="src" style={{ paddingLeft: `${hang}ch`, textIndent: `-${hang}ch` }}>
              {highlight(line)}{i + 1 === mark && <span className="tag">← table rows</span>}
            </span>
          </div>
        )
      })}
    </pre>
  )
}

// A value inside a table cell: short values as they are, containers one item per line.
function CellValue({ value, prev, ditto = false, card = null }) {
  if (!value) return <span className="muted">–</span>
  if (card && value.attrs && !ditto) return <LearnedView value={value} prev={prev} card={card} />
  // in a line-by-line table a big value that did not change is not written out again
  if (ditto && (value.items || value.entries || value.attrs) && value.r.length > 24) {
    return <span className="muted" title="Unchanged since the row above">〃</span>
  }
  // a linked list is written out, a small tree is drawn (new nodes highlighted), a big one is summed up
  const inner = innerShape(value)
  if (inner) {
    if (inner.shape.kind === 'linked') return <span className="wrap wide">{shapeText(inner.value)}</span>
    const tree = treeOf(inner.value, inner.shape)
    if (measure(tree).count > 15) return <span className="wrap">{describeShape(inner.value)}</span>
    const before = prev && innerShape(prev)
    return <TreeDrawing tree={tree} compact prev={before && before.shape.kind === inner.shape.kind ? treeOf(before.value, before.shape) : null} />
  }
  if (value.attrs) {
    // an object that is not a node: its attributes, one per line, with any table it holds spelled out
    return (
      <div className="lines">
        {Object.entries(value.attrs).slice(0, 6).map(([name, v]) => (v.entries && v.entries.length ? (
          <div key={name}>
            <span className="muted">.{name}</span>
            {v.entries.slice(0, 8).map(([k, x], i) => <div key={i} style={{ paddingLeft: 10 }}>{k.r} → {x.r}</div>)}
          </div>
        ) : <div key={name}><span className="muted">.{name} = </span>{v.r.length > 40 ? `${v.r.slice(0, 39)}…` : v.r}</div>))}
      </div>
    )
  }
  if (value.entries) {
    if (!value.entries.length) return <span>{'{ }'}</span>
    const shown = value.entries.slice(0, 10)
    return (
      <div className="lines">
        {shown.map(([k, v], i) => <div key={i}>{k.r} → {v.r}</div>)}
        {value.len > shown.length && <div className="muted">… +{value.len - shown.length}</div>}
      </div>
    )
  }
  if (value.items) {
    if (!value.items.length) return <span>{value.t === 'set' ? '{ }' : '[ ]'}</span>
    // plain values stay on one (wrapping) line; a list of tuples reads better one per line
    const plain = value.items.every((item) => !item.items && !item.entries && !item.attrs)
    if (value.r.length <= 24) return <span>{value.r}</span>
    if (plain) return <span className="wrap">{value.r}</span>
    const shown = value.items.slice(0, 9)
    return (
      <div className="lines">
        {shown.map((item, i) => <div key={i}>{item.r}</div>)}
        {value.len > shown.length && <div className="muted">… +{value.len - shown.length}</div>}
      </div>
    )
  }
  return <span>{value.r}</span>
}

function Working({ actions }) {
  return (
    <ul className="work">
      {actions.map((line, i) => (
        <li key={i} className={`k-${line.kind}`}>
          <code>{line.text}</code>
          {line.sub?.length > 0 && (
            <div className="sub">{line.sub.map((s, j) => <code key={j} className={`k-${s.kind}`}>{s.text}</code>)}</div>
          )}
        </li>
      ))}
    </ul>
  )
}

function TraceTable({ table, views = {} }) {
  const scalars = table.columns.filter((c) => !c.container)
  const containers = table.columns.filter((c) => c.container)
  const cell = (row, col, i) => {
    const earlier = table.rows.slice(0, i).reverse().find((r) => r.cells?.[col.name])
    const value = row.cells[col.name]?.value
    const changed = row.cells[col.name]?.changed
    const ditto = table.mode === 'steps' && !changed && Boolean(earlier) && Boolean(table.rows[i - 1]?.cells?.[col.name])
    return (
      <td key={col.name} className={`val ${changed ? 'changed' : ''} ${(innerShape(value) || views[col.name]) && !ditto ? 'drawn' : ''}`}>
        <CellValue value={value} prev={earlier?.cells[col.name].value} ditto={ditto} card={views[col.name]} />
      </td>
    )
  }
  const span = 2 + table.columns.length + (table.mode === 'steps' ? 1 : 0)
  return (
    <div className="table-wrap">
      <table className="trace">
        <thead>
          <tr>
            <th className="step">{table.mode === 'calls' ? 'CALL' : 'STEP'}</th>
            {table.mode === 'steps' && <th className="code">LINE EXECUTED</th>}
            {scalars.map((c) => <th key={c.name} className="scalar">{c.name}</th>)}
            <th className="action">ACTION / EXPLANATION</th>
            {containers.map((c) => <th key={c.name} className="container">{c.name}</th>)}
          </tr>
        </thead>
        <tbody>
          {table.rows.map((row, i) => (row.gap ? (
            <tr key={i} className="gap"><td colSpan={span}>… {row.gap} more rows are not shown …</td></tr>
          ) : (
            <tr key={i} className={row.restart ? 'restart' : ''}>
              <td className="step" style={row.indent ? { paddingLeft: 8 + row.indent * 10 } : undefined}>
                <b>{row.label}</b>{row.tag && table.mode !== 'steps' && <span>({row.tag})</span>}
              </td>
              {table.mode === 'steps' && <td className="code"><span className="muted">{row.tag}</span><code>{row.code}</code></td>}
              {scalars.map((c) => cell(row, c, i))}
              <td className="action"><Working actions={row.actions} /></td>
              {containers.map((c) => cell(row, c, i))}
            </tr>
          )))}
        </tbody>
      </table>
    </div>
  )
}

const CHECK_ICON = { confirmed: CircleCheck, contradicted: CircleX, unseen: CircleHelp }

// A class the agent cannot name. It can ask the configured language model, compare the answer with
// what the run showed, and - if the learner agrees - keep it, so that next time no model is needed.
function Unknown({ item, teacher, ask, onLearned }) {
  const [state, setState] = useState({ phase: 'idle' })
  const propose = async () => {
    setState({ phase: 'asking' })
    try {
      const reply = await ask(item.variable)
      setState(reply.ok ? { phase: 'answer', reply } : { phase: 'failed', message: reply.message })
    } catch (err) {
      setState({ phase: 'failed', message: err.message })
    }
  }
  const keep = async () => {
    setState({ ...state, phase: 'saving' })
    const result = await api.learnSave(state.reply.id).catch((err) => ({ ok: false, message: err.message }))
    if (result.ok) onLearned(item.cls, result.card)
    else setState({ phase: 'failed', message: result.message })
  }
  const reply = state.reply
  return (
    <div className="unknown">
      <div className="unknown-head">
        <CircleHelp size={17} />
        <span><b>{item.variable}</b> is a <code>{item.cls}</code> object. I have no rule and no card that names this class
          (methods: {item.methods.filter((m) => m !== '__init__').join(', ') || 'none'}).</span>
      </div>
      {state.phase === 'idle' && (teacher
        ? <button className="btn sm primary" onClick={propose}><BrainCircuit size={14} />Ask {teacher} what it is</button>
        : <p className="muted small">No language model is set up, so I cannot ask. Start Ollama, or add an API key in <code>backend/.env</code>, and this button appears. The program is still traced and drawn as usual.</p>)}
      {state.phase === 'asking' && <p className="muted small"><LoaderCircle size={13} className="spin" /> Asking {teacher}… a local model can take half a minute.</p>}
      {state.phase === 'failed' && <p className="small" style={{ color: 'var(--red)' }}>{state.message} <button className="btn sm" onClick={propose}>Try again</button></p>}
      {(state.phase === 'answer' || state.phase === 'saving') && reply.structure === false && <p className="small">{reply.message}</p>}
      {(state.phase === 'answer' || state.phase === 'saving') && reply.structure && (
        <div className="proposal">
          <p className="small"><b>{reply.teacher}</b> says this is a <b>{reply.card.name}</b>: {reply.card.idea}</p>
          <p className="lbl2">Compared with what the program actually did</p>
          <ul className="checks">
            {reply.checks.map((check, i) => {
              const Icon = CHECK_ICON[check.result] || CircleHelp
              return <li key={i} className={check.result}><Icon size={15} /><span><b>{check.result === 'unseen' ? 'not seen in this run' : check.result}</b> — <Inline text={check.claim} />. <span className="muted"><Inline text={check.evidence} /></span></span></li>
            })}
          </ul>
          <p className="lbl2">How it works (the model's words — read them critically)</p>
          <ul className="points">{reply.card.how.map((line, i) => <li key={i}><Inline text={line} /></li>)}</ul>
          <ul className="points" style={{ marginTop: 6 }}>{reply.card.notes.map((line, i) => <li key={i}><Inline text={line} /></li>)}</ul>
          <p className="small" style={{ marginTop: 10 }}>{reply.message}</p>
          <div className="row" style={{ marginTop: 8 }}>
            <button className="btn sm green" disabled={!reply.savable || state.phase === 'saving'} onClick={keep}><BadgeCheck size={14} />Remember this</button>
            <button className="btn sm" onClick={() => setState({ phase: 'idle' })}>Discard</button>
            <span className="muted small">Once remembered, I recognise this structure myself — no model needed.</span>
          </div>
        </div>
      )}
    </div>
  )
}

function ExampleInput({ sheet }) {
  const graphs = sheet.fixed.map((f) => ({ ...f, graph: asGraph(f.value) }))
  const nothing = !sheet.inputs.length && !sheet.fixed.length
  return (
    <>
      {nothing && <p className="muted">This program takes no input: every value is written in the code.</p>}
      {graphs.filter((f) => f.graph).map((f) => (
        <div key={f.name} className="given">
          <div className="given-name">{f.name}</div>
          <GraphDrawing graph={f.graph} marks={sheet.marks} />
        </div>
      ))}
      {graphs.some((f) => f.graph) && (sheet.marks.start || sheet.marks.goal) && (
        <p className="legend">
          {sheet.marks.start && <span><i className="mark from" />start {sheet.marks.start}</span>}
          {sheet.marks.goal && <span><i className="mark to" />goal {sheet.marks.goal}</span>}
        </p>
      )}
      {graphs.filter((f) => !f.graph).map((f) => (
        <div key={f.name} className="given">
          {f.value.entries ? (
            <>
              <div className="given-name">{f.name}</div>
              <div className="pairs">{f.value.entries.slice(0, 14).map(([k, v], i) => <span key={i}>{f.name}[{k.r}] = {v.r}</span>)}</div>
            </>
          ) : f.value.items ? (
            <><div className="given-name">{f.name}</div><Structure value={f.value} /></>
          ) : <div className="pairs"><span><b>{f.name}</b> = {f.value.r}</span></div>}
        </div>
      ))}
      {sheet.inputs.length > 0 && (
        <div className="given">
          <div className="given-name">typed when the program asked</div>
          <div className="typed-list">
            {sheet.inputs.slice(0, 24).map((item, i) => <div key={i}><span className="muted">{item.prompt || '(next line)'}</span> <b>{item.value}</b></div>)}
            {sheet.inputs.length > 24 && <div className="muted">… and {sheet.inputs.length - 24} more lines</div>}
          </div>
        </div>
      )}
    </>
  )
}

export default function SheetPage() {
  const { code, language, input, ensureRun, setPage, setGoal, noteLearned, project, filename, signature: projectKey, traced } = useApp()
  const [sheet, setSheet] = useState(null)
  const [rows, setRows] = useState('auto')
  const [busy, setBusy] = useState(false)
  const [problem, setProblem] = useState('')
  const builtFor = useRef('')
  const lastRun = useRef(null)   // the input and seed the sheet was built from
  const signature = `${projectKey}\u0000${input}`

  const build = useCallback(async (choice) => {
    setBusy(true)
    setProblem('')
    const ready = await ensureRun()   // waits here while the learner answers the program's input
    if (!ready) { setBusy(false); return }
    try {
      const made = await api.sheet({ code, language, ...project, stdin: ready.stdin, seed: ready.seed, rows: choice })
      lastRun.current = ready
      setSheet({ ...made, filename })
      builtFor.current = `${projectKey}\u0000${ready.stdin}`
    } catch (err) {
      setProblem(`The study sheet could not be built: ${err.message}`)
    } finally {
      setBusy(false)
    }
  }, [code, language, project, filename, projectKey, ensureRun])

  useEffect(() => {
    if (traced) build('auto')
    // build once when the page opens; later rebuilds are explicit
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // The browser offers the page title as the name of the PDF, so the sheet is saved under the file's own name.
  const print = () => {
    const before = document.title
    const restore = () => { document.title = before; window.removeEventListener('afterprint', restore) }
    window.addEventListener('afterprint', restore)
    document.title = baseOf(sheet?.filename || filename)
    window.print()
  }

  if (!traced) {
    return <div className="sheet-shell"><div className="card"><Empty icon={<TableProperties size={30} />}>Study sheets are built from line-by-line traces. {LANGS[language].label} cannot be traced on this computer, so there is no run to tabulate.</Empty></div></div>
  }
  const noInput = Boolean(sheet?.ok) && !sheet.inputs.length && !sheet.fixed.length
  const hasBuilt = Boolean(sheet?.ok) && ((sheet.structures?.length || 0) + (sheet.unknown?.length || 0)) > 0
  const builtItems = sheet?.ok ? [
    ...(sheet.structures || []).map((item) => (
      <div key={item.name} className="built-item">
        <div className="given-name">{item.name} <span>{item.kind}</span>{item.learned && <span className="learned-tag">learned</span>}</div>
        {item.view ? <LearnedView value={item.value} card={item} /> : <Structure value={item.value} />}
        <ul className="points">{item.facts.slice(0, 4).map((fact, i) => <li key={i}><Inline text={fact} /></li>)}</ul>
      </div>
    )),
    ...(sheet.unknown || []).map((item) => (
      <div key={item.variable} className="built-item">
        <div className="given-name">{item.variable} <span>{item.cls} object</span></div>
        <Structure value={sheet.unknown_values?.[item.variable]} />
        <Unknown item={item} teacher={sheet.teacher} ask={(variable) => api.learnPropose({ code, language, ...project, stdin: lastRun.current?.stdin || '', seed: lastRun.current?.seed, variable })}
          onLearned={(cls, card) => { noteLearned(cls, card); build(rows) }} />
      </div>
    )),
  ] : []
  const outdated = sheet?.ok && builtFor.current && builtFor.current !== signature && !busy
  const choose = (value) => { setRows(value); build(value) }
  return (
    <div className="sheet-shell">
      <div className="sheet-bar">
        <label className="row small" style={{ gap: 8 }}>Table rows
          <select className="field" style={{ width: 'auto', padding: '6px 10px', fontWeight: 600 }} value={rows} disabled={busy || !sheet?.ok}
            onChange={(e) => choose(e.target.value)} aria-label="What each table row shows">
            <option value="auto">Auto{sheet?.ok && rows === 'auto' ? `: ${sheet.table.mode === 'loop' ? 'the main loop' : sheet.table.mode === 'calls' ? 'one row per call' : 'your program, line by line'}` : ''}</option>
            {sheet?.ok && sheet.loops.map((lp) => (
              <option key={lp.line} value={`loop:${lp.line}`}>Line {lp.line}: {lp.header.slice(0, 34)} ({lp.iterations} passes)</option>
            ))}
            {sheet?.ok && sheet.has_calls && <option value="calls">Function calls</option>}
            <option value="steps">Every executed line</option>
          </select>
        </label>
        <span style={{ flex: 1 }} />
        <button className="btn" onClick={() => setPage('Editor')}><Code2 size={15} />Edit code</button>
        <button className="btn" onClick={() => build(rows)} disabled={busy}><RefreshCw size={15} className={busy ? 'spin' : ''} />Rebuild</button>
        <button className="btn primary" onClick={print} disabled={!sheet?.ok} title={`Saves as ${baseOf(sheet?.filename || filename)}.pdf`}><Printer size={15} />Print / Save as PDF</button>
      </div>

      <InputGate>This program asks for input. Answer its questions here; the sheet is then built from that run.</InputGate>
      {problem && <div className="banner red"><TriangleAlert size={16} />{problem}</div>}
      {outdated && <div className="banner"><TriangleAlert size={16} />The code or its input changed after this sheet was made. Press Rebuild.</div>}
      {busy && !sheet && <div className="card"><Empty icon={<LoaderCircle size={28} className="spin" />}>Running the program and building the sheet…</Empty></div>}
      {sheet && !sheet.ok && (
        <div className="card">
          <Empty icon={<TriangleAlert size={28} />}
            action={sheet.reason === 'syntax' && <button className="btn primary" onClick={() => { setGoal('debug'); setPage('AI Agent') }}><Bot size={15} />Ask the agent to fix it</button>}>
            {sheet.message}
          </Empty>
        </div>
      )}

      {sheet?.ok && (
        <article className="sheet" aria-label="Study sheet">
          {/* the pictures of the structures: drawn once, placed where the layout has room for them */}
          <header className="sheet-head">
            <div>
              <span className="kicker">STUDY SHEET<span className="of-file">{sheet.filename || filename}</span></span>
              <h2><Inline text={sheet.title} /></h2>
              {sheet.idea && <p className="idea">{sheet.idea}</p>}
            </div>
            <div className="brand">CodeLens AI<span>traced from a real run · {sheet.steps} steps</span>
              {sheet.learned_card && <span className="learned-tag" title="This explanation is a card the agent learned; see Learn → What the agent knows">explanation learned from {sheet.learned_card.taught_by}</span>}
            </div>
          </header>

          {sheet.error && (
            <div className="banner red" style={{ marginBottom: 14 }}>
              <TriangleAlert size={16} />
              <span>This run stopped with <b>{sheet.error.type}</b>{sheet.error.line ? ` on line ${sheet.error.line}` : ''}: {sheet.error.message}. The table shows everything up to that point.</span>
            </div>
          )}

          <div className="sheet-top">
            {/* With no input to show, the first box holds the picture of what the program builds. */}
            {!noInput ? <section className="sbox blue"><h3>Example input</h3><ExampleInput sheet={sheet} /></section>
              : hasBuilt ? <section className="sbox teal"><h3>What this program builds</h3><div className="built-stack">{builtItems}</div></section>
                : (
                  <section className="sbox blue">
                    <h3>Starting values</h3>
                    {sheet.starting?.length > 0
                      ? <div className="pairs" style={{ display: 'grid', gap: 6 }}>{sheet.starting.map((v) => <span key={v.name}><b>{v.name}</b> = {v.value}</span>)}</div>
                      : <p className="muted">This program reads no input and starts from no stored data: everything is computed as it runs.</p>}
                    <p className="muted small" style={{ marginTop: 10 }}>The program reads no input, so these values written in the code are what it works on.</p>
                  </section>
                )}
            <section className="sbox purple">
              <h3>Variables</h3>
              <dl className="glossary">
                {sheet.variables.map((v) => (
                  <div key={v.name}>
                    <dt>{v.name}</dt>
                    <dd><span className="kind">{v.role}</span><Inline text={v.meaning} /></dd>
                  </div>
                ))}
              </dl>
              {sheet.idea && <p className="keyidea">{sheet.idea}</p>}
            </section>
            <section className="sbox navy"><h3>Code (for reference)</h3><CodeListing code={sheet.code} mark={sheet.table.loop_line} /></section>
          </div>

          {!noInput && hasBuilt && (
            <section className="sbox teal built">
              <h3>Data structures at the end of the run</h3>
              <div className="built-grid">{builtItems}</div>
            </section>
          )}

          <section className="sbox table">
            <h3>Trace table</h3>
            <p className="caption"><Inline text={sheet.table.caption} /></p>
            <TraceTable table={sheet.table} views={Object.fromEntries((sheet.structures || []).filter((s) => s.view).map((s) => [s.variable, s]))} />
          </section>

          <div className="sheet-bottom">
            <section className="sbox green">
              <h3>Final output</h3>
              {sheet.output.trim() ? <pre className="out">{sheet.output.replace(/\n$/, '')}</pre> : <p className="muted">The program printed nothing.</p>}
            </section>
            <section className="sbox purple">
              <h3>{sheet.recognised ? 'How it works (in simple words)' : 'What each line does'}</h3>
              <ul className="points">{sheet.how.map((line, i) => <li key={i}><Inline text={line} /></li>)}</ul>
            </section>
            <section className="sbox orange">
              <h3>Important notes</h3>
              <ul className="points">{sheet.notes.map((line, i) => <li key={i}><Inline text={line} /></li>)}</ul>
            </section>
          </div>
        </article>
      )}
    </div>
  )
}
