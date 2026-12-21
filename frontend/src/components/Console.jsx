// The program's console. It behaves like a terminal: when the program reaches
// input() and nothing was prepared for it, the prompt appears here and the
// learner types the answer in place.
import { useEffect, useRef, useState } from 'react'
import { CornerDownLeft, Keyboard, SquareTerminal } from 'lucide-react'
import { useApp } from '../store.jsx'

const STATUS = {
  ok: ['green', 'finished'],
  error: ['red', 'error'],
  compile_error: ['red', 'compile error'],
  step_limit: ['amber', 'stopped: too many steps'],
  timeout: ['amber', 'stopped: timeout'],
  unreachable: ['red', 'backend offline'],
  unavailable: ['amber', 'toolchain missing'],
  needs_input: ['blue', 'waiting for input'],
}

// Cut the output into plain text and the parts the learner typed, so those can be coloured.
function segments(text, spans) {
  const parts = []
  let at = 0
  for (const [start, end] of spans) {
    if (start >= text.length) break
    if (start > at) parts.push({ text: text.slice(at, start) })
    parts.push({ text: text.slice(start, Math.min(end, text.length)), typed: true })
    at = Math.min(end, text.length)
  }
  if (at < text.length) parts.push({ text: text.slice(at) })
  return parts
}

export function Console({ upTo = null }) {
  const { trace, stale, running, waitingForInput, answer, endInput, typed, keepAnswers } = useApp()
  const [draft, setDraft] = useState('')
  const field = useRef(null)
  const screen = useRef(null)
  const ahead = useRef([])     // answers typed or pasted while the program was still running
  const asking = waitingForInput && upTo == null
  const text = !trace ? '' : upTo == null ? trace.stdout : trace.stdout.slice(0, upTo)

  useEffect(() => {
    if (running) return
    if (!asking) { ahead.current = []; return }
    if (ahead.current.length) answer(ahead.current.shift())
    else field.current?.focus({ preventScroll: true })
    // `answer` changes with every run; the run finishing is what matters here
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [asking, running, trace])

  // like a terminal, the newest line stays in view
  useEffect(() => {
    if (screen.current && upTo == null) screen.current.scrollTop = screen.current.scrollHeight
  }, [text, asking, upTo])

  if (!trace) {
    return (
      <div className="console">
        <div className="console-head"><SquareTerminal size={16} />Console</div>
        <p className="placeholder">{running ? 'Running…' : 'Press Run. Output appears here, and if the program asks for input you type it here.'}</p>
      </div>
    )
  }
  const [tone, label] = STATUS[trace.status] || ['gray', trace.status]
  const err = trace.error
  const send = (lines) => {
    if (!lines.length) return
    if (running) { ahead.current.push(...lines); return }
    ahead.current.push(...lines.slice(1))
    answer(lines[0])
  }
  const submit = () => {
    const value = draft
    setDraft('')
    send([value])
  }
  // several lines pasted at once answer several questions, one line each
  const paste = (e) => {
    const pasted = e.clipboardData.getData('text')
    if (!/\n/.test(pasted)) return
    e.preventDefault()
    const lines = (draft + pasted).replace(/\r/g, '').split('\n')
    setDraft(lines.pop())
    send(lines)
  }
  return (
    <div className="console" onClick={() => asking && field.current?.focus()}>
      <div className="console-head">
        <SquareTerminal size={16} />Console
        <span className="grow" />
        {stale && <span className="chip gray">from the previous run</span>}
        <span className={`chip ${tone}`}>{label}</span>
      </div>
      {text || asking ? (
        <pre ref={screen} className="screen">
          {segments(text, trace.input_spans || []).map((part, i) => (part.typed ? <span key={i} className="typed">{part.text}</span> : part.text))}
          {asking && (
            <input ref={field} className="console-input" value={draft} spellCheck={false}
              autoComplete="off" aria-label={`Input for: ${trace.waiting?.prompt || 'the program'}`}
              style={{ width: `${Math.max(draft.length + 2, 14)}ch` }}
              onChange={(e) => setDraft(e.target.value)} onPaste={paste}
              onKeyDown={(e) => {
                if (e.key === 'Enter') { e.preventDefault(); submit() }
                // Ctrl+D / Ctrl+Z on an empty line: "no more input", as in a terminal
                if ((e.ctrlKey || e.metaKey) && (e.key === 'd' || e.key === 'z') && !draft) { e.preventDefault(); endInput() }
              }} />
          )}
        </pre>
      ) : <p className="placeholder">{upTo == null ? '(the program printed nothing)' : '(nothing printed yet at this step)'}</p>}
      {asking && (
        <div className="console-wait">
          <Keyboard size={15} />
          <span>The program is waiting on line {trace.waiting?.line}. Type your answer and press <b>Enter</b>.</span>
          <button className="btn sm" onClick={submit}><CornerDownLeft size={13} />Send</button>
          <button className="btn sm plain" onClick={endInput} disabled={running}
            title="Tells the program there is nothing more to read (Ctrl+D). Use it for programs that read until the input ends.">No more input</button>
        </div>
      )}
      {upTo == null && trace.images?.length > 0 && (
        <div className="figures">
          {trace.images.map((src, i) => (
            <figure key={i}>
              <img src={src} alt={`Chart ${i + 1} drawn by the program`} />
              <figcaption>Figure {i + 1} — what <code>plt.show()</code> would have opened in a window</figcaption>
            </figure>
          ))}
        </div>
      )}
      {trace.stderr && !err && <pre className="err">{trace.stderr}</pre>}
      {err && upTo == null && (
        <>
          <pre className="err">{err.type}{err.line ? ` (line ${err.line})` : ''}: {err.message}</pre>
          {trace.diagnostics?.length > 1 && (
            <pre className="err" style={{ opacity: 0.8 }}>{trace.diagnostics.slice(1, 5).map((d) => `line ${d.line}: ${d.severity}: ${d.message}`).join('\n')}</pre>
          )}
          {err.friendly && err.friendly !== err.message && (
            <div className="hint"><b>What this means: </b>{err.friendly}{err.common_causes && <> <b>Usual causes: </b>{err.common_causes}</>}</div>
          )}
        </>
      )}
      {upTo == null && !asking && !stale && typed.length > 0 && (
        <div className="console-wait done">
          <span>You typed {typed.length} answer{typed.length === 1 ? '' : 's'}. The next Run will ask again.</span>
          <button className="btn sm" onClick={keepAnswers} title="Copies your answers into the Input box so every run uses them">Keep these answers</button>
        </div>
      )}
    </div>
  )
}

// Shown on pages that need a finished run: lets the learner answer the program's questions in place.
export function InputGate({ children }) {
  const { waitingForInput } = useApp()
  if (!waitingForInput) return null
  return (
    <div className="gate">
      <div className="banner info"><Keyboard size={16} /><span>{children || 'This program asks for input. Answer its questions here and the page continues by itself.'}</span></div>
      <Console />
    </div>
  )
}
