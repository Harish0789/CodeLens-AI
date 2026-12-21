// Small shared building blocks.
import { useEffect, useRef, useState } from 'react'
import { FileCode2, FileText, Pencil, Play, Plus, X } from 'lucide-react'
import CodeEditor from './CodeEditor.jsx'
import { MAX_FILES, fileKind, useApp } from '../store.jsx'

export function Card({ title, icon, right, children, className = '', style }) {
  return (
    <section className={`card ${className}`} style={style}>
      {(title || right) && (
        <div className="card-head">
          {icon && <span className="icon">{icon}</span>}
          {title && <h3>{title}</h3>}
          <span className="grow" />
          {right}
        </div>
      )}
      {children}
    </section>
  )
}

export function Empty({ icon, children, action }) {
  return (
    <div className="empty">
      {icon}
      <div>{children}</div>
      {action}
    </div>
  )
}

// The files of the project, one tab each. The learner names them, adds more and closes them;
// the tab of a program is also the switch for which program is run and studied.
export function FileTabs() {
  const { files, view, program, selectFile, addFile, renameFile, closeFile } = useApp()
  const [editing, setEditing] = useState(null)   // id of the tab whose name is being typed
  const [draft, setDraft] = useState('')
  const box = useRef(null)
  const strip = useRef(null)

  useEffect(() => {
    if (editing != null) { box.current?.focus(); box.current?.select() }
  }, [editing])
  // the open tab stays in sight when there are more tabs than fit
  useEffect(() => {
    strip.current?.querySelector('.tab.active')?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  }, [view.id, files.length])

  const startRename = (file) => { setDraft(file.name); setEditing(file.id) }
  const finish = (save) => {
    if (save && editing != null && draft.trim()) renameFile(editing, draft)
    setEditing(null)
  }
  const create = () => {
    const id = addFile('untitled')
    if (id != null) { setDraft(''); setEditing(id) }
  }
  const close = (file) => {
    const worthAsking = file.text.trim() && !file.pristine
    if (worthAsking && !window.confirm(`Close ${file.name}? What is written in it will be removed from the project.`)) return
    closeFile(file.id)
  }
  const several = files.length > 1
  const programs = files.filter((f) => fileKind(f.name).runnable).length

  return (
    <div className="file-tabs" ref={strip} role="tablist" aria-label="Files of the project">
      {files.map((file) => {
        const open = file.id === view.id
        const kind = fileKind(file.name)
        const isProgram = file.id === program.id
        const closable = several && (!kind.runnable || programs > 1)
        if (editing === file.id) {
          return (
            <span key={file.id} className="tab active naming">
              <input ref={box} className="tab-name" value={draft} spellCheck={false} maxLength={60} aria-label="File name"
                placeholder={file.name} style={{ width: `${Math.max(draft.length, file.name.length, 8) + 2}ch` }}
                onChange={(e) => setDraft(e.target.value)} onBlur={() => finish(true)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') { e.preventDefault(); finish(true) }
                  if (e.key === 'Escape') { e.preventDefault(); finish(false) }
                }} />
            </span>
          )
        }
        return (
          <span key={file.id} className={`tab ${open ? 'active' : ''} ${isProgram ? 'program' : ''}`}>
            <button className="tab-open" role="tab" aria-selected={open} onClick={() => selectFile(file.id)}
              onDoubleClick={() => startRename(file)}
              title={isProgram && several ? `${file.name} — the program that Run runs. Double-click to rename.`
                : kind.runnable ? `${file.name} — click to study this program. Double-click to rename.`
                  : `${file.name} — a file your program can read or include. Double-click to rename.`}>
              {isProgram && several ? <Play size={11} fill="currentColor" className="tab-mark" />
                : kind.runnable ? <FileCode2 size={13} className="tab-mark dim" /> : <FileText size={13} className="tab-mark dim" />}
              {file.name}
            </button>
            {open && (
              <button className="tab-act" onClick={() => startRename(file)} title="Rename this file" aria-label={`Rename ${file.name}`}><Pencil size={12} /></button>
            )}
            {open && closable && (
              <button className="tab-act" onClick={() => close(file)} title="Close this file" aria-label={`Close ${file.name}`}><X size={13} /></button>
            )}
          </span>
        )
      })}
      {files.length < MAX_FILES && (
        <button className="tab-add" onClick={create} title="New file (a second program, a module to import, or a data file)" aria-label="New file">
          <Plus size={15} />
        </button>
      )}
    </div>
  )
}

// The two-column workspace used by every page except Home: editor on the left.
export function Workspace({ children, highlight, onRun, hint }) {
  const { view, program } = useApp()
  const aside = view.id !== program.id ? `Run uses ${program.name}; ${view.name} travels with it` : hint
  return (
    <div className="workspace">
      <div className="tabs">
        <FileTabs />
        {aside && <span className="hint">{aside}</span>}
      </div>
      <div className="split">
        <div className="left"><CodeEditor highlight={highlight} onRun={onRun} /></div>
        <div className="right">{children}</div>
      </div>
    </div>
  )
}

export function Diff({ rows }) {
  // keep three lines of context around every change
  const keep = new Set()
  rows.forEach((row, i) => {
    if (row.op !== ' ') for (let k = i - 3; k <= i + 3; k += 1) keep.add(k)
  })
  const shown = rows.map((row, i) => ({ row, i })).filter(({ i }) => keep.has(i))
  if (!shown.length) return null
  return (
    <div className="diff" role="table" aria-label="Changes made by the fix">
      {shown.map(({ row, i }, k) => (
        <div key={i}>
          {k > 0 && shown[k - 1].i !== i - 1 && <div className="dl"><span className="ln" /><span className="ln" /><span className="sign">⋮</span><span /></div>}
          <div className={`dl ${row.op === '+' ? 'add' : row.op === '-' ? 'del' : ''}`}>
            <span className="ln">{row.old ?? ''}</span>
            <span className="ln">{row.new ?? ''}</span>
            <span className="sign">{row.op.trim()}</span>
            <span>{row.text || ' '}</span>
          </div>
        </div>
      ))}
    </div>
  )
}

export const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`
