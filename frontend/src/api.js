// Thin client for the CodeLens API. All URLs are relative: the dev server
// proxies /api to the backend, and the backend can also serve the built app.
async function unwrap(res) {
  if (!res.ok) {
    let detail = res.statusText
    try {
      const body = await res.json()
      detail = typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail)
    } catch { /* not JSON */ }
    throw new Error(detail || `Request failed (${res.status})`)
  }
  return res.json()
}

const get = (path) => fetch(path).then(unwrap)
const post = (path, body) =>
  fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).then(unwrap)
const remove = (path) => fetch(path, { method: 'DELETE' }).then(unwrap)

export const api = {
  health: () => get('/api/health'),
  metrics: () => get('/api/metrics'),
  run: (body) => post('/api/run', body),
  analyze: (body) => post('/api/analyze', body),
  sheet: (body) => post('/api/sheet', body),
  quiz: (body) => post('/api/quiz/generate', body),
  submitQuiz: (body) => post('/api/quiz/submit', body),
  feedback: (body) => post('/api/feedback', body),
  // the agent's learning element: ask about an unknown structure, keep the answer, list / forget what it knows
  learnPropose: (body) => post('/api/learn/propose', body),
  learnSave: (id) => post('/api/learn/save', { id }),
  knowledge: () => get('/api/knowledge'),
  forget: (id) => remove(`/api/knowledge/${encodeURIComponent(id)}`),
}

// The agent endpoint streams Server-Sent Events over a POST response.
export async function streamAgent(body, onEvent, signal, personal) {
  const headers = { 'Content-Type': 'application/json' }
  if (body.brain === 'personal') {
    headers['X-CodeLens-Key'] = personal.key.trim()
    body = { ...body, provider_url: personal.base.trim(), provider_model: personal.model.trim() }
  }
  const res = await fetch('/api/agent/run', {
    method: 'POST', headers, body: JSON.stringify(body), signal, redirect: 'error',
  })
  if (!res.ok || !res.body) await unwrap(res)
  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  for (;;) {
    const { value, done } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    let cut
    while ((cut = buffer.indexOf('\n\n')) !== -1) {
      const chunk = buffer.slice(0, cut)
      buffer = buffer.slice(cut + 2)
      for (const line of chunk.split('\n')) {
        if (line.startsWith('data: ')) onEvent(JSON.parse(line.slice(6)))
      }
    }
  }
}
