import { BarChart3, Bot, BrainCircuit, CircleCheckBig, Code2, Eye, GraduationCap, MessageSquareText, Play, ScanSearch, Sparkles, TableProperties, Wrench, Zap } from 'lucide-react'
import { useApp } from '../store.jsx'

const FEATURES = [
  { page: 'Editor', icon: Code2, color: 'var(--accent)', soft: 'var(--accent-soft)', title: 'Interactive Coding', text: 'Write and run code; the console asks for input like a real terminal.' },
  { page: 'Visualizer', icon: Eye, color: 'var(--blue)', soft: 'var(--blue-soft)', title: 'Execution Visualizer', text: 'Step forwards and backwards through the real run and watch every variable.' },
  { page: 'Study Sheet', icon: TableProperties, color: 'var(--amber)', soft: 'var(--amber-soft)', title: 'Study Sheet', text: 'A printable trace table of any program: every pass, every value, the working shown.' },
  { page: 'AI Agent', icon: Bot, color: 'var(--purple)', soft: 'var(--purple-soft)', title: 'Agentic AI', text: 'An agent that plans, calls tools, tests its own fixes and explains from evidence.' },
  { page: 'Code Analysis', icon: BarChart3, color: 'var(--green)', soft: 'var(--green-soft)', title: 'Detect Before Running', text: 'Likely bugs, complexity, quality, syntax tree and flowchart from static analysis.' },
  { page: 'Learn', icon: GraduationCap, color: 'var(--red)', soft: 'var(--red-soft)', title: 'Check Your Understanding', text: 'Quizzes generated from your own program’s trace, with progress metrics.' },
]

const LOOP = [
  { icon: ScanSearch, title: 'Perceive', text: 'Static analysis and a real traced execution give the agent facts, not guesses.' },
  { icon: BrainCircuit, title: 'Reason', text: 'Forward-chaining rules or an LLM decide what the evidence means and what to try.' },
  { icon: Wrench, title: 'Act', text: 'It calls tools: inspect steps, follow a variable, patch the code, run a what-if.' },
  { icon: CircleCheckBig, title: 'Verify', text: 'Every candidate fix is re-executed. If it fails, the agent goes round again.' },
  { icon: MessageSquareText, title: 'Explain', text: 'The answer cites the steps, lines and values it actually observed.' },
]

export default function Home() {
  const { setPage, loadExample, examples, health, online, refreshHealth } = useApp()
  const tryAgent = () => {
    const bug = examples.find((e) => e.id === 'two_problems')
    if (bug) loadExample(bug)
    setPage('AI Agent')
  }
  return (
    <div>
      <div className="hero">
        <div>
          <span className="badge"><Sparkles size={15} />Agentic AI for Program Understanding</span>
          <h1>CodeLens <span>AI</span></h1>
          <p className="tagline">Write • Run • Visualize • Understand</p>
          <p className="lead">
            Follow a program one line at a time. Check how each variable changes, predict the next step,
            then print a study sheet for revision. The agent can try fixes on your sample input.
          </p>
          <div className="cta">
            <button className="btn dark" onClick={() => setPage('Editor')}><Play size={18} fill="currentColor" />Get Started</button>
            <button className="btn outline" onClick={tryAgent}><Bot size={18} />Watch the agent fix a bug</button>
          </div>
        </div>
        <div className="snippet" aria-hidden="true">
          <div className="bubble"><Zap size={16} fill="currentColor" />Explain this code…</div>
          <div className="file"><span>MAIN.PY</span><span>● ● ●</span></div>
          <div><span className="ln">1</span>n = <span className="fn">int</span>(<span className="fn">input</span>(<span className="st">"Enter a number: "</span>))</div>
          <div><span className="ln">2</span>fact = 1</div>
          <div><span className="ln">3</span><span className="kw">for</span> i <span className="kw">in</span> <span className="fn">range</span>(1, n + 1):</div>
          <div><span className="ln">4</span>    fact = fact * i</div>
          <div><span className="ln">5</span><span className="fn">print</span>(<span className="st">"Factorial:"</span>, fact)</div>
        </div>
      </div>

      <section className="language-check" aria-labelledby="tools-title">
        <div className="tools-title">
          <h2 id="tools-title">Languages on this computer</h2>
          <button className="btn outline" onClick={refreshHealth}>Check again</button>
        </div>
        {online && health?.languages ? (
          <ul>
            {health.languages.map((lang) => (
              <li key={lang.id}>
                <strong>{lang.label}</strong>
                <span className={lang.trace ? 'ready' : 'limited'}>
                  {lang.trace ? 'Run and trace' : lang.available ? 'Run only' : 'Setup needed'}
                </span>
                {lang.hint && <small>{lang.hint}</small>}
              </li>
            ))}
          </ul>
        ) : <p>{online === false ? 'Start the local backend, then check again.' : 'Checking installed tools…'}</p>}
        <p>Only use trusted code. Programs and suggested fixes run locally and can access your files and network.</p>
      </section>

      <div className="features">
        {FEATURES.map(({ page, icon: Icon, color, soft, title, text }) => (
          <button key={title} className="feature" onClick={() => setPage(page)}>
            <div className="icon" style={{ background: soft, color }}><Icon size={22} /></div>
            <h3>{title}</h3>
            <p>{text}</p>
          </button>
        ))}
      </div>

      <div className="loop">
        <h2>How the agent works</h2>
        <p className="muted small">A sense → think → act loop that repeats until its goal test passes.</p>
        <div className="loop-steps">
          {LOOP.map(({ icon: Icon, title, text }, i) => (
            <div key={title} className="loop-step">
              <b><Icon size={17} color="var(--accent)" />{i + 1}. {title}</b>
              {text}
            </div>
          ))}
        </div>
      </div>
    </div>
  )
}
