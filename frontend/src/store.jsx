// Application state shared by all pages: the learner's project (one or more
// named files), the last execution trace and static analysis of the program
// being studied, and the current agent run.
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react'
import { api, streamAgent } from './api.js'

export const LANGS = {
  python: { label: 'Python', file: 'main.py', ext: 'py', monaco: 'python' },
  java: { label: 'Java', file: 'Main.java', ext: 'java', monaco: 'java' },
  c: { label: 'C', file: 'main.c', ext: 'c', monaco: 'c' },
  cpp: { label: 'C++', file: 'main.cpp', ext: 'cpp', monaco: 'cpp' },
  javascript: { label: 'JavaScript', file: 'main.js', ext: 'js', monaco: 'javascript' },
}

export const TEMPLATES = {
  python: { stdin: '', code: 'x = 10\nfor i in range(3):\n    x = x + i\n\nprint(x)\n' },
  java: {
    stdin: '5',
    code: 'import java.util.Scanner;\n\npublic class Main {\n    public static void main(String[] args) {\n        Scanner in = new Scanner(System.in);\n        int n = in.nextInt();\n        long fact = 1;\n        for (int i = 1; i <= n; i++) {\n            fact *= i;\n        }\n        System.out.println("Factorial: " + fact);\n    }\n}\n',
  },
  c: {
    stdin: '5',
    code: '#include <stdio.h>\n\nint main(void) {\n    int n;\n    scanf("%d", &n);\n    long fact = 1;\n    for (int i = 1; i <= n; i++) {\n        fact *= i;\n    }\n    printf("Factorial: %ld\\n", fact);\n    return 0;\n}\n',
  },
  cpp: {
    stdin: '5',
    code: '#include <iostream>\n\nint main() {\n    int n;\n    std::cin >> n;\n    long long fact = 1;\n    for (int i = 1; i <= n; i++) {\n        fact *= i;\n    }\n    std::cout << "Factorial: " << fact << std::endl;\n    return 0;\n}\n',
  },
  javascript: {
    stdin: '5',
    code: "const input = require('fs').readFileSync(0, 'utf8').trim().split('\\n');\nconst n = Number(input[0]);\nlet fact = 1;\nfor (let i = 1; i <= n; i++) {\n  fact *= i;\n}\nconsole.log('Factorial:', fact);\n",
  },
}

// ---- files of the project ---------------------------------------------------
// The extension decides what a file is: a program in one of the five languages
// (it can be run), a header, or a data file the program reads.
const EXTENSIONS = {
  py: ['python', true], java: ['java', true], c: ['c', true], h: ['c', false],
  cpp: ['cpp', true], cc: ['cpp', true], cxx: ['cpp', true], hpp: ['cpp', false],
  js: ['javascript', true], mjs: ['javascript', true],
}
const OTHER_MONACO = { md: 'markdown', xml: 'xml' }   // data files are shown as plain text
export const MAX_FILES = 20
const STORE_KEY = 'codelens-project'

export const extOf = (name) => (name.includes('.') ? name.split('.').pop().toLowerCase() : '')
export const baseOf = (name) => (name.includes('.') ? name.slice(0, name.lastIndexOf('.')) : name)
export function fileKind(name) {
  const hit = EXTENSIONS[extOf(name)]
  return {
    language: hit ? hit[0] : null,
    runnable: Boolean(hit && hit[1]),
    monaco: hit ? LANGS[hit[0]].monaco : OTHER_MONACO[extOf(name)] || 'plaintext',
  }
}

// A name the learner typed, made safe to be a file name; a name without an extension gets `fallbackExt`.
export function cleanName(raw, fallbackExt = 'py') {
  let name = String(raw || '').replace(/\\/g, '/').split('/').pop().trim()
  name = name.replace(/[^A-Za-z0-9._\- ]/g, '').replace(/^\.+/, '').slice(0, 60).trim()
  if (!name) return ''
  if (!name.includes('.') || name.endsWith('.')) name = `${name.replace(/\.+$/, '')}.${fallbackExt}`
  return name
}

function uniqueName(name, files, exceptId = null) {
  const taken = new Set(files.filter((f) => f.id !== exceptId).map((f) => f.name.toLowerCase()))
  if (!taken.has(name.toLowerCase())) return name
  const base = baseOf(name)
  const ext = extOf(name)
  for (let n = 2; n < 200; n += 1) {
    const next = `${base}${n}${ext ? `.${ext}` : ''}`
    if (!taken.has(next.toLowerCase())) return next
  }
  return name
}

const starter = () => [{ id: 1, name: LANGS.python.file, text: TEMPLATES.python.code, stdin: TEMPLATES.python.stdin, pristine: true }]

function loadProject() {
  try {
    const saved = JSON.parse(localStorage.getItem(STORE_KEY) || 'null')
    if (!saved || !Array.isArray(saved.files) || !saved.files.length) return null
    const files = saved.files.slice(0, MAX_FILES)
      .filter((f) => f && typeof f.name === 'string' && typeof f.text === 'string' && cleanName(f.name) === f.name)
      .map((f, i) => ({ id: i + 1, name: f.name, text: f.text, stdin: typeof f.stdin === 'string' ? f.stdin : '', pristine: Boolean(f.pristine) }))
    if (!files.some((f) => fileKind(f.name).runnable)) return null
    const byName = (name) => files.find((f) => f.name === name)
    const main = byName(saved.main) && fileKind(saved.main).runnable ? byName(saved.main) : files.find((f) => fileKind(f.name).runnable)
    return { files, viewId: (byName(saved.view) || main).id, mainId: main.id }
  } catch {
    return null
  }
}

const IDLE_AGENT = { status: 'idle', events: [], plan: null, final: null, start: null, error: null, rated: 0 }
const Ctx = createContext(null)
export const useApp = () => useContext(Ctx)

// Input for a run = the lines prepared in the Input box, then the answers typed in the console.
const joinInput = (prepared, typed) => {
  const lines = prepared === '' ? [] : prepared.replace(/\n$/, '').split('\n')
  return lines.concat(typed).join('\n')
}
const newSeed = () => Math.floor(Math.random() * 1e9)

export function AppProvider({ children }) {
  const restored = useRef(undefined)
  if (restored.current === undefined) restored.current = loadProject()
  const [page, setPage] = useState('Home')
  const [dark, setDark] = useState(() => localStorage.getItem('codelens-theme') === 'dark')
  const [files, setFiles] = useState(() => restored.current?.files || starter())
  const [viewId, setViewId] = useState(() => restored.current?.viewId || 1)     // the tab shown in the editor
  const [mainId, setMainId] = useState(() => restored.current?.mainId || 1)     // the program that Run runs
  const nextId = useRef(0)
  if (!nextId.current) nextId.current = Math.max(...files.map((f) => f.id)) + 1
  const [typed, setTyped] = useState([])        // answers given in the console during the current session
  const [seed, setSeed] = useState(newSeed)     // keeps `random` identical across the re-runs of a session
  const [expected, setExpected] = useState('')
  const [health, setHealth] = useState(null)
  const [online, setOnline] = useState(null)
  const [examples, setExamples] = useState([])
  const [trace, setTrace] = useState(null)
  const [traceKey, setTraceKey] = useState('')
  const [analysis, setAnalysis] = useState(null)
  const [running, setRunning] = useState(false)
  const [step, setStep] = useState(0)
  const [reveal, setReveal] = useState(null)
  const [goal, setGoal] = useState('auto')
  const [question, setQuestion] = useState('')
  const [brain, setBrain] = useState('auto')
  const [agent, setAgent] = useState(IDLE_AGENT)
  const abortRef = useRef(null)
  const analysisSeq = useRef(0)
  const waiter = useRef(null)   // whoever is waiting for the program to finish asking for input
  const stash = useRef(new Map())   // file id -> the last run of that program, shown again when its tab is reopened

  // The program being studied is the last program tab the learner was on; a data file or a header
  // can be open in the editor while the program stays the same.
  const program = files.find((f) => f.id === mainId) || files.find((f) => fileKind(f.name).runnable) || files[0]
  const view = files.find((f) => f.id === viewId) || program
  const language = fileKind(program.name).language || 'python'
  const code = program.text
  const stdin = program.stdin || ''
  const filename = program.name
  // the other files travel with every request, so the program can import / include / open them
  const othersKey = JSON.stringify(files.filter((f) => f.id !== program.id).map((f) => [f.name, f.text]))
  const project = useMemo(() => ({ filename, files: Object.fromEntries(JSON.parse(othersKey)) }), [filename, othersKey])
  const traced = language === 'python' || Boolean(health?.languages?.find((l) => l.id === language)?.trace)

  // the newest project, also between two renders (several files can be opened in one go)
  const live = useRef(null)
  live.current = { files, viewId: view.id }

  const input = joinInput(stdin, typed)
  const keyOf = (text) => `${filename}\u0000${code}\u0000${text}\u0000${othersKey}`
  const signature = keyOf('')
  const key = keyOf(input)
  const stale = Boolean(trace) && traceKey !== key
  const waitingForInput = Boolean(trace) && !stale && trace.status === 'needs_input'

  useEffect(() => { localStorage.setItem('codelens-theme', dark ? 'dark' : 'light') }, [dark])

  // the project is kept between visits (this browser only)
  useEffect(() => {
    const timer = setTimeout(() => {
      try {
        localStorage.setItem(STORE_KEY, JSON.stringify({
          files: files.map(({ name, text, stdin: prepared, pristine }) => ({ name, text, stdin: prepared || '', pristine })),
          view: view.name, main: program.name,
        }))
      } catch { /* storage full or switched off: the project simply is not remembered */ }
    }, 400)
    return () => clearTimeout(timer)
  }, [files, view.name, program.name])

  const refreshHealth = useCallback(() => {
    api.health().then((h) => { setHealth(h); setOnline(true) }).catch(() => setOnline(false))
  }, [])

  useEffect(() => {
    refreshHealth()
    api.examples().then(setExamples).catch(() => {})
    const timer = setInterval(refreshHealth, 20000)
    return () => clearInterval(timer)
  }, [refreshHealth])

  // Static analysis follows the code as it is typed (debounced).
  useEffect(() => {
    const seq = ++analysisSeq.current
    const timer = setTimeout(() => {
      api.analyze({ code, language })
        .then((result) => { if (seq === analysisSeq.current) setAnalysis(result) })
        .catch(() => {})
    }, 450)
    return () => clearTimeout(timer)
  }, [code, language])

  const settle = useCallback((result, answers, usedSeed) => {
    // a run that is no longer asking for input releases whoever was waiting for it
    if (result && result.status !== 'needs_input' && waiter.current) {
      waiter.current({ trace: result, stdin: joinInput(stdin, answers), seed: usedSeed })
      waiter.current = null
    }
  }, [stdin])

  // `closed`: the learner said there is no more input, so the program is told so (end of file)
  // instead of being stopped to ask again.
  const execute = useCallback(async (answers, usedSeed, closed = false) => {
    const fullInput = joinInput(stdin, answers)
    const usedKey = `${filename}\u0000${code}\u0000${fullInput}\u0000${othersKey}`
    setRunning(true)
    try {
      const result = await api.run({ code, language, ...project, stdin: fullInput, interactive: traced && !closed, seed: usedSeed })
      setTrace(result)
      setTraceKey(usedKey)
      setStep(0)
      setOnline(true)
      settle(result, answers, usedSeed)
      return result
    } catch (err) {
      setTrace({
        status: 'unreachable', stdout: '', steps: [], stats: { steps: 0, line_counts: {} }, final_vars: {}, input_spans: [],
        error: { type: 'Connection problem', message: String(err.message || err), friendly: 'The CodeLens backend did not answer. Start it with start.bat (or `uvicorn app.main:app --port 8000` in the backend folder).' },
      })
      setTraceKey(usedKey)
      setOnline(false)
      if (waiter.current) { waiter.current(null); waiter.current = null }
      return null
    } finally {
      setRunning(false)
    }
  }, [code, language, filename, othersKey, project, traced, stdin, settle])

  // Run from the start: the program asks again for anything not prepared in the Input box.
  const run = useCallback(() => {
    const fresh = newSeed()
    setTyped([])
    setSeed(fresh)
    return execute([], fresh)
  }, [execute])

  // The learner answered the program's question in the console.
  const answer = useCallback((text) => {
    const answers = [...typed, text]
    setTyped(answers)
    return execute(answers, seed)
  }, [typed, seed, execute])

  // "That was all the input" - what Ctrl+D (Ctrl+Z on Windows) says to a program in a terminal.
  const endInput = useCallback(() => execute(typed, seed, true), [typed, seed, execute])

  // Resolves with { trace, stdin, seed } once the program has run with all the input it asks for.
  const ensureRun = useCallback(async () => {
    if (waiter.current) { waiter.current(null); waiter.current = null }
    if (trace && !stale && !['needs_input', 'unreachable'].includes(trace.status)) return { trace, stdin: input, seed }
    return new Promise((resolve) => {
      waiter.current = resolve
      if (waitingForInput) return        // the console is already asking; wait for the answers
      const fresh = newSeed()
      setTyped([])
      setSeed(fresh)
      execute([], fresh)
    })
  }, [trace, stale, input, seed, waitingForInput, execute])

  const patchProgram = useCallback((change) => {
    setFiles((list) => list.map((f) => (f.id === program.id ? { ...f, ...change } : f)))
  }, [program.id])

  const setStdin = useCallback((text) => patchProgram({ stdin: text }), [patchProgram])
  const setCode = useCallback((text) => patchProgram({ text, pristine: false }), [patchProgram])
  // what is typed in the editor goes to the file whose tab is open
  const setViewText = useCallback((text) => {
    setFiles((list) => list.map((f) => (f.id === viewId && f.text !== text ? { ...f, text, pristine: false } : f)))
  }, [viewId])

  const keepAnswers = useCallback(() => {
    setStdin(joinInput(stdin, typed))
    setTyped([])
  }, [stdin, typed, setStdin])

  const stopAgent = useCallback(() => {
    abortRef.current?.abort()
    setAgent((a) => (a.status === 'running' ? { ...a, status: 'stopped' } : a))
  }, [])

  const runAgent = useCallback(async () => {
    abortRef.current?.abort()
    const controller = new AbortController()
    abortRef.current = controller
    let ready = { stdin: input, seed }
    if (traced) {
      // the agent must see the same input the learner gave, so collect it first
      setAgent({ ...IDLE_AGENT, status: 'preparing' })
      ready = await ensureRun()
      if (!ready || controller.signal.aborted) { setAgent(IDLE_AGENT); return }
    }
    const request = {
      code, language, ...project, goal, question, brain, stdin: ready.stdin, seed: ready.seed,
      expected_output: expected.trim() ? expected : null,
    }
    setAgent({ ...IDLE_AGENT, status: 'running', request })
    try {
      await streamAgent(request, (event) => {
        setAgent((a) => {
          if (event.type === 'start') return { ...a, start: event }
          if (event.type === 'plan') return { ...a, plan: event, events: [...a.events, event] }
          if (event.type === 'final') return { ...a, final: event, status: 'done' }
          if (event.type === 'error') return { ...a, error: event.message, status: 'error' }
          return { ...a, events: [...a.events, event] }
        })
      }, controller.signal)
      setAgent((a) => (a.status === 'running' ? { ...a, status: 'error', error: 'The agent stream ended without an answer.' } : a))
      setOnline(true)
    } catch (err) {
      if (err.name === 'AbortError') return
      setAgent((a) => ({ ...a, status: 'error', error: `Could not reach the agent: ${err.message || err}` }))
      setOnline(false)
    }
  }, [code, language, project, traced, input, seed, goal, question, brain, expected, ensureRun])

  const runId = agent.final?.run_id
  const rateAgent = useCallback((rating) => {
    if (runId) api.feedback({ run_id: runId, rating }).catch(() => {})
    setAgent((a) => ({ ...a, rated: rating }))
  }, [runId])

  const reset = useCallback(() => {
    abortRef.current?.abort()
    if (waiter.current) { waiter.current(null); waiter.current = null }
    setTyped([])
    setTrace(null)
    setAgent(IDLE_AGENT)
    setStep(0)
  }, [])

  // ---- tabs ----
  // Makes another file the program being studied. The run of the program that is left is put aside
  // and comes back with its tab, so looking into a second file does not throw the trace away.
  const study = useCallback((id, keep = true) => {
    abortRef.current?.abort()
    if (waiter.current) { waiter.current(null); waiter.current = null }
    const leaving = id !== program.id
    if (leaving && keep) {
      stash.current.set(program.id, { trace, traceKey, typed, seed, step, expected, agent: agent.status === 'done' ? agent : IDLE_AGENT })
    }
    const back = leaving ? stash.current.get(id) : null
    stash.current.delete(id)
    setTrace(back?.trace || null)
    setTraceKey(back?.traceKey || '')
    setTyped(back?.typed || [])
    setSeed(back?.seed ?? newSeed())
    setStep(back?.step || 0)
    setExpected(back?.expected || '')
    setAgent(back?.agent || IDLE_AGENT)
    setMainId(id)
  }, [program.id, trace, traceKey, typed, seed, step, expected, agent])

  // Going to a program's tab makes it the program that runs; a data file or header only opens for editing.
  const selectFile = useCallback((id) => {
    const file = files.find((f) => f.id === id)
    if (!file) return
    setViewId(id)
    if (fileKind(file.name).runnable && id !== program.id) study(id)
  }, [files, program.id, study])

  // Puts a file into the project and opens its tab. A tab that still holds an untouched starter or
  // example is replaced, so looking through the examples does not pile up tabs.
  const place = useCallback((name, text, extra = {}) => {
    const now = live.current
    const runnable = fileKind(name).runnable
    const current = now.files.find((f) => f.id === now.viewId)
    const same = now.files.find((f) => f.name.toLowerCase() === name.toLowerCase())
    // an untouched starter or example makes room for the program that is opened
    const spare = runnable ? (current?.pristine ? current : now.files.find((f) => f.pristine)) : null
    const reuse = same || spare || null
    if (!reuse && now.files.length >= MAX_FILES) return null
    const id = reuse ? reuse.id : nextId.current++
    const file = { id, name: reuse && !same ? uniqueName(name, now.files, id) : name, text, stdin: '', pristine: false, ...extra }
    const next = reuse ? now.files.map((f) => (f.id === id ? file : f)) : [...now.files, file]
    live.current = { files: next, viewId: id }
    setFiles(next)
    setViewId(id)
    stash.current.delete(id)      // new text under this tab: an older run of it means nothing now
    if (runnable) study(id)
    return id
  }, [study])

  const addFile = useCallback((rawName) => {
    const name = uniqueName(cleanName(rawName || 'untitled', LANGS[language].ext), files)
    return name ? place(name, '', {}) : null
  }, [files, language, place])

  const renameFile = useCallback((id, rawName) => {
    const file = files.find((f) => f.id === id)
    if (!file) return false
    let name = cleanName(rawName, extOf(file.name) || 'txt')
    if (!name) return false
    // a project always keeps one program that can run
    const others = files.some((f) => f.id !== id && fileKind(f.name).runnable)
    if (!others && !fileKind(name).runnable) name = `${baseOf(name)}.${extOf(file.name)}`
    name = uniqueName(name, files, id)
    if (name === file.name) return true
    setFiles((list) => list.map((f) => (f.id === id ? { ...f, name, pristine: false } : f)))
    const was = fileKind(file.name)
    const now = fileKind(name)
    stash.current.delete(id)
    if (id === program.id && !now.runnable) {
      study(files.find((f) => f.id !== id && fileKind(f.name).runnable).id, false)
    } else if (id === program.id && was.language !== now.language) {
      reset()
    } else if (id === viewId && now.runnable && id !== program.id) {
      study(id)
    }
    return true
  }, [files, program.id, viewId, reset, study])

  const closeFile = useCallback((id) => {
    const rest = files.filter((f) => f.id !== id)
    if (!rest.some((f) => fileKind(f.name).runnable)) return false
    setFiles(rest)
    stash.current.delete(id)
    if (id === program.id) {
      const next = rest.find((f) => fileKind(f.name).runnable)
      study(next.id, false)
      if (id === viewId) setViewId(next.id)
    } else if (id === viewId) {
      setViewId(program.id)
    }
    return true
  }, [files, program.id, viewId, study])

  // Choosing a language turns the program's file into a file of that language.
  const setLanguage = useCallback((next) => {
    if (next === language || !LANGS[next]) return
    const untouched = !code.trim() || code.trim() === TEMPLATES[language].code.trim()
    const isDefault = program.name === LANGS[language].file
    const name = uniqueName(isDefault ? LANGS[next].file : `${baseOf(program.name)}.${LANGS[next].ext}`, files, program.id)
    setFiles((list) => list.map((f) => (f.id === program.id ? {
      ...f, name,
      text: untouched ? TEMPLATES[next].code : f.text,
      stdin: (f.stdin || '') === TEMPLATES[language].stdin ? TEMPLATES[next].stdin : f.stdin,
      pristine: untouched,
    } : f)))
    setViewId(program.id)
    reset()
  }, [language, code, program.id, program.name, files, reset])

  const loadExample = useCallback((example) => {
    if (place(`${example.id || 'example'}.py`, example.code, { stdin: example.stdin || '', pristine: true }) == null) return
    setExpected(example.expected_output || '')
  }, [place])

  // The agent was just taught what a class is: the trace on screen is drawn with that knowledge at once.
  const noteLearned = useCallback((cls, card) => {
    setTrace((t) => (t ? { ...t, learned: { ...(t.learned || {}), [cls]: { name: card.name, view: card.view, field: card.field, front: card.front, card: card.id } } } : t))
  }, [])
  const dropLearned = useCallback((cardId) => {
    setTrace((t) => (t?.learned ? { ...t, learned: Object.fromEntries(Object.entries(t.learned).filter(([, v]) => v.card !== cardId)) } : t))
  }, [])

  // A file chosen from the computer becomes a tab of the project, under its own name.
  const openFile = useCallback((name, text) => {
    const clean = cleanName(name, 'txt')
    if (!clean) return null
    return place(clean, text.replace(/\r\n?/g, '\n'))
  }, [place])

  const applyFix = useCallback((fixed) => {
    setCode(fixed.endsWith('\n') ? fixed : `${fixed}\n`)
    setViewId(program.id)
    setTrace(null)
  }, [setCode, program.id])

  const showLine = useCallback((line) => {
    setViewId(program.id)     // line numbers always refer to the program
    setReveal({ line, nonce: Date.now() })
  }, [program.id])

  const value = useMemo(() => ({
    page, setPage, dark, setDark, language, setLanguage, code, setCode, stdin, setStdin, typed, input, seed,
    files, view, program, filename, project, signature, traced, setViewText, selectFile, addFile, renameFile, closeFile,
    expected, setExpected, health, online, examples, trace, stale, waitingForInput, analysis, running,
    run, answer, endInput, ensureRun, keepAnswers, step, setStep, reveal, showLine, goal, setGoal, question, setQuestion,
    brain, setBrain, agent, runAgent, stopAgent, rateAgent, loadExample, openFile, noteLearned, dropLearned, applyFix, refreshHealth,
  }), [page, dark, language, setLanguage, code, setCode, stdin, setStdin, typed, input, seed,
    files, view, program, filename, project, signature, traced, setViewText, selectFile, addFile, renameFile, closeFile,
    expected, health, online, examples, trace, stale, waitingForInput, analysis, running, run, answer, endInput, ensureRun,
    keepAnswers, step, reveal, showLine, goal, question, brain, agent, runAgent, stopAgent, rateAgent, loadExample,
    applyFix, refreshHealth, openFile, noteLearned, dropLearned])

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>
}
