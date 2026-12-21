// The code editor card: language menu, example menu, copy, Run - and the
// Monaco editor itself with live issue markers and the execution highlight.
import { useEffect, useRef, useState } from 'react'
import Editor from '@monaco-editor/react'
import { BookOpen, Check, ChevronDown, Copy, FolderOpen, LoaderCircle, Play } from 'lucide-react'
import monaco from '../monaco-setup.js'
import { LANGS, baseOf, fileKind, useApp } from '../store.jsx'

const SEVERITY = {
  error: monaco.MarkerSeverity.Error,
  warning: monaco.MarkerSeverity.Warning,
  info: monaco.MarkerSeverity.Info,
}

function markersFor(analysis, model) {
  if (!analysis || analysis.language !== 'python') return []
  const lineCount = model.getLineCount()
  const whole = (line) => {
    const ln = Math.min(Math.max(line || 1, 1), lineCount)
    return { startLineNumber: ln, endLineNumber: ln, startColumn: model.getLineFirstNonWhitespaceColumn(ln) || 1, endColumn: model.getLineMaxColumn(ln) }
  }
  if (analysis.syntax_error) {
    const err = analysis.syntax_error
    return [{ ...whole(err.line), severity: SEVERITY.error, message: `${err.type}: ${err.message}\n${err.hint}` }]
  }
  return (analysis.issues || []).map((issue) => ({
    ...whole(issue.line), severity: SEVERITY[issue.severity] || SEVERITY.info,
    message: issue.hint ? `${issue.message}\n${issue.hint}` : issue.message,
  }))
}

export default function CodeEditor({ highlight = null, onRun }) {
  const app = useApp()
  const { language, setLanguage, health, examples, analysis, running, reveal, stale, trace, view, program, files, setViewText } = app
  const onProgram = view.id === program.id     // markers and the execution highlight belong to the program
  const editorRef = useRef(null)
  const decorations = useRef(null)
  const runRef = useRef(null)
  const [menu, setMenu] = useState(null)
  const [copied, setCopied] = useState(false)
  const [ready, setReady] = useState(false)
  runRef.current = onRun || app.run

  const onMount = (editor) => {
    editorRef.current = editor
    decorations.current = editor.createDecorationsCollection([])
    editor.addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyCode.Enter, () => runRef.current())
    setReady(true)
  }

  useEffect(() => {
    const model = editorRef.current?.getModel()
    if (model) monaco.editor.setModelMarkers(model, 'codelens', onProgram ? markersFor(analysis, model) : [])
  }, [analysis, ready, view.id, onProgram])

  useEffect(() => {
    const editor = editorRef.current
    if (!editor || !decorations.current) return
    const max = editor.getModel()?.getLineCount() || 0
    if (!onProgram || !highlight || !highlight.line || highlight.line > max) {
      decorations.current.set([])
      return undefined
    }
    const error = highlight.kind === 'error'
    decorations.current.set([{
      range: new monaco.Range(highlight.line, 1, highlight.line, 1),
      options: { isWholeLine: true, className: error ? 'error-line' : 'exec-line', linesDecorationsClassName: error ? 'error-glyph' : 'exec-glyph' },
    }])
    editor.revealLineInCenterIfOutsideViewport(highlight.line)
    // each tab has its own text model: take the mark off this one before another tab is shown
    return () => decorations.current?.set([])
  }, [highlight?.line, highlight?.kind, ready, view.id, onProgram])

  useEffect(() => {
    if (reveal && editorRef.current) {
      editorRef.current.revealLineInCenter(reveal.line)
      editorRef.current.setPosition({ lineNumber: reveal.line, column: 1 })
      editorRef.current.focus()
    }
  }, [reveal])

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(view.text)
      setCopied(true)
      setTimeout(() => setCopied(false), 1400)
    } catch { /* clipboard unavailable */ }
  }

  const picker = useRef(null)
  const pick = async (e) => {
    const chosen = [...(e.target.files || [])].filter((file) => file.size <= 400000).slice(0, 12)
    e.target.value = ''   // choosing the same file again must work
    const loaded = await Promise.all(chosen.map(async (file) => ({ name: file.name, text: await file.text() })))
    // The last file opened becomes the open tab. Data files and headers go first, then modules that
    // another chosen file imports; the program that uses them (or has a main) ends up in front.
    const rank = (file) => {
      if (!fileKind(file.name).runnable) return 0
      const base = baseOf(file.name).replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
      const used = loaded.some((other) => other !== file
        && new RegExp(`(?:import|from|include|require)\\b[^\\n]*\\b${base}\\b`).test(other.text))
      const entry = /^main\./i.test(file.name) || /__main__|\bint\s+main\s*\(|static\s+void\s+main\s*\(/.test(file.text)
      return 1 + (used ? 0 : 2) + (entry ? 1 : 0)
    }
    loaded.sort((a, b) => rank(a) - rank(b))
    for (const file of loaded) app.openFile(file.name, file.text)
  }

  const languages = health?.languages || Object.keys(LANGS).map((id) => ({ id, label: LANGS[id].label, available: id === 'python', trace: id === 'python' }))
  const groups = [...new Set(examples.map((e) => e.group))]
  const counts = analysis?.quality?.counts
  const lines = view.text.split('\n').length
  const several = files.length > 1

  return (
    <div className="editor-card">
      {menu && <div style={{ position: 'fixed', inset: 0, zIndex: 20 }} onClick={() => setMenu(null)} />}
      <div className="editor-bar">
        <div style={{ position: 'relative', zIndex: menu === 'lang' ? 31 : 'auto' }}>
          <button className="pill" onClick={() => setMenu(menu === 'lang' ? null : 'lang')} aria-haspopup="menu">
            <span className="lang-dot" />{LANGS[language].label}<ChevronDown size={14} />
          </button>
          {menu === 'lang' && (
            <div className="menu" role="menu">
              {languages.map((lang) => (
                <button key={lang.id} role="menuitem" disabled={!lang.available}
                  className={`menu-item ${lang.id === language ? 'active' : ''}`}
                  title={lang.available ? '' : `Needs ${(lang.missing || []).join(', ')} installed on this machine`}
                  onClick={() => { setLanguage(lang.id); setMenu(null) }}>
                  {lang.label}
                  <small>{!lang.available ? 'not installed' : lang.trace ? 'full tracing' : 'run + agent'}</small>
                </button>
              ))}
            </div>
          )}
        </div>
        <div style={{ position: 'relative', zIndex: menu === 'examples' ? 31 : 'auto' }}>
          <button className="pill" onClick={() => setMenu(menu === 'examples' ? null : 'examples')} aria-haspopup="menu">
            <BookOpen size={14} />Examples<ChevronDown size={14} />
          </button>
          {menu === 'examples' && (
            <div className="menu wide" role="menu">
              {examples.length === 0 && <div className="menu-group">Start the backend to load examples</div>}
              {groups.map((group) => (
                <div key={group}>
                  <div className="menu-group">{group}</div>
                  {examples.filter((e) => e.group === group).map((example) => (
                    <button key={example.id} role="menuitem" className="menu-item"
                      onClick={() => { app.loadExample(example); setMenu(null) }}>
                      {example.title}
                    </button>
                  ))}
                </div>
              ))}
            </div>
          )}
        </div>
        <span className="grow" />
        <input ref={picker} type="file" hidden multiple onChange={pick} aria-label="Source file to open"
          accept=".py,.java,.c,.h,.cpp,.cc,.cxx,.hpp,.js,.mjs,.txt,.csv,.json,.md,text/plain" />
        <button className="ghost-btn" onClick={() => picker.current?.click()} title="Open files from your computer (each becomes a tab)" aria-label="Open a file">
          <FolderOpen size={17} />
        </button>
        <button className="ghost-btn" onClick={copy} title="Copy code" aria-label="Copy code">
          {copied ? <Check size={17} /> : <Copy size={17} />}
        </button>
        <button className="run-btn" onClick={() => runRef.current()} disabled={running} title={`Run ${program.name} (Ctrl+Enter)`}>
          {running ? <LoaderCircle size={16} className="spin" /> : <Play size={15} fill="currentColor" />}
          {running ? 'Running' : several ? `Run ${program.name.length > 18 ? `${program.name.slice(0, 16)}…` : program.name}` : 'Run'}
        </button>
      </div>
      <Editor
        height="clamp(360px, calc(100vh - 318px), 860px)"
        path={`tab-${view.id}`}
        language={fileKind(view.name).monaco}
        theme="codelens"
        value={view.text}
        onChange={(value) => setViewText(value ?? '')}
        onMount={onMount}
        loading={<div style={{ color: '#8a8078', padding: 20 }}>Loading editor…</div>}
        options={{
          fontSize: 14.5, fontFamily: "'JetBrains Mono', 'Cascadia Code', Consolas, monospace", fontLigatures: false,
          minimap: { enabled: false }, scrollBeyondLastLine: false, automaticLayout: true, tabSize: 4,
          padding: { top: 14, bottom: 14 }, lineNumbersMinChars: 3, renderLineHighlight: 'line',
          scrollbar: { verticalScrollbarSize: 10, horizontalScrollbarSize: 10 }, overviewRulerLanes: 0,
          fixedOverflowWidgets: true,
        }}
      />
      <div className="editor-foot">
        <span>{view.name}</span>
        <span>{lines} lines</span>
        {onProgram && analysis?.language === 'python' && counts && (
          analysis.syntax_error
            ? <span className="bad">syntax error on line {analysis.syntax_error.line}</span>
            : counts.error + counts.warning === 0
              ? <span className="ok">no problems detected</span>
              : <span className={counts.error ? 'bad' : 'warn'}>{[counts.error && `${counts.error} error${counts.error > 1 ? 's' : ''}`, counts.warning && `${counts.warning} warning${counts.warning > 1 ? 's' : ''}`].filter(Boolean).join(', ')} found before running</span>
        )}
        <span style={{ flex: 1 }} />
        {trace && stale && <span className="warn">{several ? 'the project changed since the last run' : 'code changed since the last run'}</span>}
        <span className="shortcut">Ctrl+Enter to run</span>
      </div>
    </div>
  )
}
