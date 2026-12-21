import { useEffect, useState } from 'react'
import { BarChart3, BookOpen, Bot, Code2, Eye, GraduationCap, Home as HomeIcon, Moon, PanelLeftClose, PanelLeftOpen, RefreshCcw, Sun, TableProperties } from 'lucide-react'
import { useApp } from './store.jsx'
import Updates from './components/Updates.jsx'
import Home from './pages/Home.jsx'
import EditorPage from './pages/EditorPage.jsx'
import VisualizerPage from './pages/VisualizerPage.jsx'
import AgentPage from './pages/AgentPage.jsx'
import AnalysisPage from './pages/AnalysisPage.jsx'
import LearnPage from './pages/LearnPage.jsx'
import SheetPage from './pages/SheetPage.jsx'

// What this interface needs from the engine (backend). An engine that reports less was started
// before the latest update: it has to be restarted, or pages will show old or missing results.
const NEEDS_API = 8

const PAGES = [
  { name: 'Home', icon: HomeIcon, view: Home, subtitle: 'Write · Run · Visualize · Understand' },
  { name: 'Editor', icon: Code2, view: EditorPage, subtitle: 'Programs run on your computer. Only run code you trust.' },
  { name: 'Visualizer', icon: Eye, view: VisualizerPage, subtitle: 'Step through the real execution, one line at a time.' },
  { name: 'Study Sheet', icon: TableProperties, view: SheetPage, tag: 'NEW', subtitle: 'A one-page trace table of your program, with the working shown.' },
  { name: 'AI Agent', icon: Bot, view: AgentPage, tag: 'AGENT', subtitle: 'An agent that plans, uses tools, verifies its fixes and explains.' },
  { name: 'Code Analysis', icon: BarChart3, view: AnalysisPage, subtitle: 'What can be known before the program runs.' },
  { name: 'Learn', icon: GraduationCap, view: LearnPage, subtitle: 'Predict the execution, then check yourself against the trace.' },
]

export default function App() {
  const { page, setPage, dark, setDark, online, health, brain: selection } = useApp()
  const current = PAGES.find((p) => p.name === page) || PAGES[0]
  const View = current.view
  const brain = selection === 'personal' ? { label: 'My API' }
    : health?.brains?.find((b) => b.id === (selection === 'auto' ? health.default_brain : selection))
  // the sidebar can be folded down to its icons to give the page more room
  const [folded, setFolded] = useState(() => localStorage.getItem('codelens-sidebar') === 'folded')
  useEffect(() => { localStorage.setItem('codelens-sidebar', folded ? 'folded' : 'open') }, [folded])
  useEffect(() => {
    const onKey = (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'b' && !e.target.closest?.('.monaco-editor')) {
        e.preventDefault()
        setFolded((f) => !f)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  return (
    <div className={`app ${dark ? 'dark' : ''} ${folded ? 'folded' : ''}`}>
      <aside className="sidebar">
        <div className="logo"><Code2 size={26} strokeWidth={2.4} /><span>CodeLens <strong>AI</strong></span></div>
        <nav className="nav" aria-label="Main">
          {PAGES.map(({ name, icon: Icon, tag }) => (
            <button key={name} className={`nav-item ${page === name ? 'active' : ''}`} onClick={() => setPage(name)}
              aria-current={page === name ? 'page' : undefined} title={name}>
              <Icon size={19} />
              <span>{name}</span>
              {tag && <span className="tag">{tag}</span>}
            </button>
          ))}
        </nav>
        <div className="side-card">
          <div className="icon"><BookOpen size={19} /></div>
          <b>Learn</b><b>Visualize</b><b>Debug</b><span className="hot">with an AI agent</span>
        </div>
        <div className="side-status" title={online === false ? 'Start the backend: start.bat' : ''}>
          <span className={`dot ${online ? 'on' : online === false ? 'off' : ''}`} />
          <span>{online ? 'Backend connected' : online === false ? 'Backend not running' : 'Connecting…'}</span>
        </div>
      </aside>

      <main className="main">
        <header className="topbar">
          <div className="top-title">
            <button className="icon-btn side-toggle" onClick={() => setFolded(!folded)} aria-pressed={folded}
              title={folded ? 'Show the menu (Ctrl+B)' : 'Hide the menu (Ctrl+B)'} aria-label={folded ? 'Show the menu' : 'Hide the menu'}>
              {folded ? <PanelLeftOpen size={19} /> : <PanelLeftClose size={19} />}
            </button>
            <div>
              <h1>{current.name}</h1>
              <p>{current.subtitle}</p>
            </div>
          </div>
          <div className="top-actions">
            {health?.version && <Updates version={health.version} />}
            {brain && (
              <button className="brain-chip" onClick={() => setPage('AI Agent')} title="Choose the agent brain">
                <span className="dot on" />Agent brain: {brain.label}
              </button>
            )}
            <button className="icon-btn" onClick={() => setDark(!dark)} title="Toggle theme" aria-label="Toggle theme">
              {dark ? <Sun size={19} /> : <Moon size={19} />}
            </button>
          </div>
        </header>
        {online && health && (health.api || 0) < NEEDS_API && (
          <div className="stale-engine" role="alert">
            <RefreshCcw size={18} />
            <div>
              <b>CodeLens was updated, but this window is still running the old engine.</b> Results on this page
              come from the previous version. Close the CodeLens window (the black one that <code>start.bat</code> opened)
              and double-click <code>start.bat</code> again, then reload this page.
            </div>
          </div>
        )}
        <section className="content"><View /></section>
      </main>
    </div>
  )
}
