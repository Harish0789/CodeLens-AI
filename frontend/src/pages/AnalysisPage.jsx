// Static analysis results: complexity, quality, issues found before running,
// structure metrics, and the lexer / parser views (tokens, AST, flowchart).
import { useState } from 'react'
import { ArrowRight, BadgeCheck, Binary, Bot, ChevronDown, ChevronRight, CircleAlert, CircleCheck, Gauge, GitBranch, HardDrive, Info, ListTree, Network, ScanSearch, Timer, TriangleAlert } from 'lucide-react'
import { Card, Empty, Workspace } from '../components/common.jsx'
import FlowChart from '../components/FlowChart.jsx'
import { Inline } from '../components/Markdown.jsx'
import { useApp } from '../store.jsx'

const SEV_ICON = { error: CircleAlert, warning: TriangleAlert, info: Info }

function AstNode({ node, depth = 0 }) {
  const [open, setOpen] = useState(depth < 2)
  const kids = node.children || []
  const label = (
    <>
      {node.field && <span className="fld">{node.field}: </span>}
      {node.label}
      {node.line && <span className="ln">line {node.line}</span>}
    </>
  )
  if (!kids.length) return <li className="leaf">{label}</li>
  return (
    <li>
      <button onClick={() => setOpen(!open)} aria-expanded={open}>{open ? <ChevronDown size={13} /> : <ChevronRight size={13} />}{label}</button>
      {open && <ul>{kids.map((kid, i) => <AstNode key={i} node={kid} depth={depth + 1} />)}</ul>}
    </li>
  )
}

export default function AnalysisPage() {
  const { analysis, showLine, language, setGoal, setPage } = useApp()
  const [tab, setTab] = useState('ast')

  if (!analysis) return <Workspace><Card><Empty icon={<ScanSearch size={30} />}>Analysing…</Empty></Card></Workspace>
  if (language !== 'python' || analysis.limited) {
    return (
      <Workspace>
        <Card title="Code Analysis" icon={<ScanSearch size={18} />}>
          <Empty icon={<ScanSearch size={30} />}>{analysis.note || 'Deep static analysis is available for Python.'}</Empty>
          <div className="grid-stats">
            <div className="stat"><b>{analysis.metrics?.lines ?? 0}</b><span>lines</span></div>
            <div className="stat"><b>{analysis.metrics?.code_lines ?? 0}</b><span>code lines</span></div>
          </div>
        </Card>
      </Workspace>
    )
  }

  const { complexity, quality, issues, metrics, structure, tokens } = analysis
  const speedups = analysis.optimizations || []
  const algorithm = analysis.algorithm
  const tone = quality.score >= 75 ? '' : quality.score >= 55 ? 'fair' : 'bad'
  return (
    <Workspace hint="Updates as you type">
      {analysis.syntax_error && (
        <div className="banner red">
          <CircleAlert size={16} />
          <div><b>{analysis.syntax_error.type} on line {analysis.syntax_error.line}:</b> {analysis.syntax_error.message}. <Inline text={analysis.syntax_error.hint} /></div>
        </div>
      )}
      {complexity && (
        <>
          <div className="metric-card blue">
            <div className="icon"><Timer size={26} /></div>
            <div>
              <div className="lbl">Time complexity</div>
              <div className="big">{complexity.time}</div>
              <ul>{complexity.time_reasons.slice(0, 3).map((r, i) => <li key={i}><Inline text={r} /></li>)}</ul>
              {algorithm?.efficiency && (
                <p className="small" style={{ marginTop: 8, lineHeight: 1.55 }}>
                  This figure counts how deeply the loops are nested. What <b>{algorithm.name.toLowerCase()}</b> itself needs is given under “Make it faster” below.
                </p>
              )}
            </div>
          </div>
          <div className="metric-card purple">
            <div className="icon"><HardDrive size={26} /></div>
            <div>
              <div className="lbl">Space complexity</div>
              <div className="big">{complexity.space}</div>
              <ul>{complexity.space_reasons.slice(0, 2).map((r, i) => <li key={i}><Inline text={r} /></li>)}</ul>
            </div>
          </div>
        </>
      )}
      <div className={`quality ${tone}`}>
        <h3>{quality.score >= 75 ? <CircleCheck size={22} color="var(--green)" /> : <TriangleAlert size={22} />}Code Quality: {quality.label}<span className="grow" style={{ flex: 1 }} /><span className="mono">{quality.score}/100</span></h3>
        <div className="bar"><i style={{ width: `${quality.score}%` }} /></div>
        <p className="small" style={{ lineHeight: 1.6 }}>{quality.summary}</p>
        {complexity && <p className="muted small" style={{ marginTop: 6 }}>{complexity.note}</p>}
      </div>

      {complexity && (
        <Card className="speedups" title="Make it faster" icon={<Gauge size={18} />}
          right={<span className={`chip ${speedups.length ? 'amber' : algorithm?.efficiency ? 'gray' : 'green'}`}>{speedups.length ? `${speedups.length} suggestion${speedups.length === 1 ? '' : 's'}` : algorithm?.efficiency ? 'about the algorithm' : 'nothing to gain'}</span>}>
          {speedups.length === 0 && (
            <p className="small" style={{ lineHeight: 1.6 }}>
              {algorithm?.efficiency
                ? <><b>{algorithm.name}.</b> <Inline text={algorithm.efficiency} /></>
                : <>None of the usual time-wasters were found: no repeated scan of a list, no removal from the front of a list, no recursion that repeats itself, no work redone inside a loop. To go below <b>{complexity.time}</b> the algorithm itself would have to change.</>}
            </p>
          )}
          {speedups.map((tip, i) => (
            <div key={i} className="speedup">
              <button className="speedup-head" onClick={() => showLine(tip.line)} title="Show this line in the editor">
                <span className="line">Line {tip.line}</span>
                <span className="what"><Inline text={tip.title} /></span>
                {tip.auto && <span className="chip green" title="The agent can make this change and check that the output stays the same"><BadgeCheck size={12} />agent can apply</span>}
              </button>
              <div className="cost">
                <span className="now"><i>now</i>{tip.now}</span>
                <span className="then"><i><ArrowRight size={12} />after</i>{tip.better}</span>
              </div>
              <p className="why"><Inline text={tip.problem} /></p>
              <p className="why"><b>Change: </b><Inline text={tip.change} /></p>
              {tip.example && <pre className="sketch">{tip.example}</pre>}
            </div>
          ))}
          {speedups.length > 0 && algorithm?.efficiency && <p className="muted small" style={{ marginTop: 10, lineHeight: 1.6 }}><b>{algorithm.name}:</b> <Inline text={algorithm.efficiency} /></p>}
          {speedups.length > 0 && (
            <div className="row" style={{ marginTop: 12 }}>
              <button className="btn primary" onClick={() => { setGoal('optimize'); setPage('AI Agent') }}><Bot size={15} />Let the agent apply and verify</button>
              <span className="muted small">It rewrites the code, runs both versions and keeps a change only if the output is identical.</span>
            </div>
          )}
        </Card>
      )}

      <Card title="Detected before running" icon={<ScanSearch size={18} />}
        right={<span className={`chip ${issues.length ? 'amber' : 'green'}`}>{issues.length ? `${issues.length} finding${issues.length === 1 ? '' : 's'}` : 'all clear'}</span>}>
        {issues.length === 0 && <p className="muted small">No undefined names, risky loops, type mix-ups or unreachable code were found.</p>}
        {issues.map((issue, i) => {
          const Icon = SEV_ICON[issue.severity] || Info
          return (
            <button key={i} className="issue" onClick={() => showLine(issue.line)} title="Show this line in the editor">
              <span className={`sev ${issue.severity}`}><Icon size={15} /></span>
              <span>
                <span className="msg"><b>Line {issue.line}</b> · <Inline text={issue.message} /></span>
                {issue.hint && <div className="hint"><Inline text={issue.hint} /></div>}
              </span>
            </button>
          )
        })}
      </Card>

      {structure && (
        <Card title="Structure" icon={<Network size={18} />}>
          <div className="grid-stats">
            <div className="stat"><b>{metrics.code_lines}</b><span>code lines</span></div>
            <div className="stat"><b>{metrics.functions}</b><span>functions</span></div>
            <div className="stat"><b>{metrics.loops}</b><span>loops</span></div>
            <div className="stat"><b>{metrics.branches}</b><span>decisions</span></div>
            <div className="stat"><b>{metrics.max_nesting}</b><span>max nesting</span></div>
            <div className="stat"><b>{metrics.cyclomatic}</b><span>cyclomatic complexity</span></div>
          </div>
          {structure.functions.length > 0 && (
            <p className="small" style={{ marginTop: 14, lineHeight: 1.9 }}>
              {structure.functions.map((f) => (
                <button key={f.line} className="chip blue" style={{ marginRight: 6 }} onClick={() => showLine(f.line)}>
                  {f.name}({f.params.join(', ')}){f.recursive ? ' · recursive' : ''}
                </button>
              ))}
            </p>
          )}
        </Card>
      )}

      <Card>
        <div className="seg" style={{ marginBottom: 14 }} role="tablist">
          {[['ast', ListTree, 'Syntax tree (AST)'], ['tokens', Binary, 'Tokens'], ['flow', GitBranch, 'Flowchart']].map(([id, Icon, label]) => (
            <button key={id} role="tab" aria-selected={tab === id} className={tab === id ? 'on' : ''} onClick={() => setTab(id)}><Icon size={14} />{label}</button>
          ))}
        </div>
        {tab === 'tokens' && (
          <>
            <div className="row" style={{ marginBottom: 12 }}>
              {Object.entries(tokens.counts).map(([kind, n]) => <span key={kind} className={`tok ${kind}`}>{kind} × {n}</span>)}
            </div>
            <div className="tokens">{tokens.sample.map((t, i) => <span key={i} className={`tok ${t.kind}`} title={`${t.kind}, line ${t.line}`}>{t.text}</span>)}</div>
            <p className="muted small" style={{ marginTop: 10 }}>The lexer splits the source into {tokens.total} tokens before the parser builds the tree.</p>
          </>
        )}
        {tab === 'ast' && (analysis.ast
          ? <div className="ast"><ul><AstNode node={analysis.ast} /></ul>{analysis.ast.truncated && <p className="muted small">The tree is large; only the first part is shown.</p>}</div>
          : <Empty icon={<ListTree size={26} />}>No syntax tree: the parser stopped at the syntax error.</Empty>)}
        {tab === 'flow' && <FlowChart />}
      </Card>
    </Workspace>
  )
}
