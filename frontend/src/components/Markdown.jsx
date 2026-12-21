// A small Markdown renderer for agent answers: headings, paragraphs, lists,
// block quotes, tables, fenced code, and inline bold / italic / code.
// It builds React elements directly, so no HTML from the answer is ever injected.

const INLINE = /(`[^`\n]+`|\*\*(?:[^*`]|`[^`]*`)+\*\*|\*[^*\s][^*]*\*)/g

function inline(text, keyPrefix = 'i') {
  return text.split(INLINE).map((part, i) => {
    const key = `${keyPrefix}${i}`
    if (!part) return null
    if (part.startsWith('`') && part.endsWith('`') && part.length > 2) return <code key={key}>{part.slice(1, -1)}</code>
    if (part.startsWith('**') && part.endsWith('**') && part.length > 4) return <strong key={key}>{inline(part.slice(2, -2), `${key}b`)}</strong>
    if (part.startsWith('*') && part.endsWith('*') && part.length > 2) return <em key={key}>{inline(part.slice(1, -1), `${key}e`)}</em>
    return part
  })
}

const isRow = (line) => /^\s*\|.*\|\s*$/.test(line)
const cells = (line) => line.trim().replace(/^\||\|$/g, '').split('|').map((c) => c.trim())

function parse(markdown) {
  const lines = markdown.replace(/\r/g, '').split('\n')
  const blocks = []
  let i = 0
  while (i < lines.length) {
    const line = lines[i]
    if (!line.trim()) { i += 1; continue }
    if (line.trim().startsWith('```')) {
      const body = []
      i += 1
      while (i < lines.length && !lines[i].trim().startsWith('```')) { body.push(lines[i]); i += 1 }
      i += 1
      blocks.push({ type: 'code', text: body.join('\n') })
      continue
    }
    const heading = /^(#{1,6})\s+(.*)$/.exec(line)
    if (heading) { blocks.push({ type: 'heading', level: heading[1].length, text: heading[2].replace(/\s*#+\s*$/, '') }); i += 1; continue }
    if (/^\s*>/.test(line)) {
      const body = []
      while (i < lines.length && /^\s*>/.test(lines[i])) { body.push(lines[i].replace(/^\s*>\s?/, '')); i += 1 }
      blocks.push({ type: 'quote', text: body.join(' ') })
      continue
    }
    if (isRow(line) && i + 1 < lines.length && /^\s*\|[\s:|-]+\|\s*$/.test(lines[i + 1])) {
      const head = cells(line)
      const rows = []
      i += 2
      while (i < lines.length && isRow(lines[i])) { rows.push(cells(lines[i])); i += 1 }
      blocks.push({ type: 'table', head, rows })
      continue
    }
    const ordered = /^\s*\d+[.)]\s+/
    const bullet = /^\s*[-*•]\s+/
    if (ordered.test(line) || bullet.test(line)) {
      const kind = ordered.test(line) ? 'ol' : 'ul'
      const marker = kind === 'ol' ? ordered : bullet
      const items = []
      while (i < lines.length && lines[i].trim() && (marker.test(lines[i]) || /^\s{2,}\S/.test(lines[i]))) {
        if (marker.test(lines[i])) items.push(lines[i].replace(marker, ''))
        else items[items.length - 1] += ` ${lines[i].trim()}`
        i += 1
      }
      blocks.push({ type: kind, items })
      continue
    }
    const para = []
    while (i < lines.length && lines[i].trim() && !lines[i].trim().startsWith('```') && !/^#{1,6}\s/.test(lines[i])
      && !/^\s*>/.test(lines[i]) && !ordered.test(lines[i]) && !bullet.test(lines[i]) && !isRow(lines[i])) {
      para.push(lines[i].trim())
      i += 1
    }
    if (para.length) blocks.push({ type: 'p', text: para.join(' ') })
    else { blocks.push({ type: 'p', text: line.trim() }); i += 1 }
  }
  return blocks
}

// Inline-only rendering, for one-line texts such as step notes and agent thoughts.
export function Inline({ text }) {
  return <>{inline(String(text ?? ''))}</>
}

export default function Markdown({ text }) {
  if (!text) return null
  return (
    <div className="md">
      {parse(text).map((block, k) => {
        if (block.type === 'code') return <pre key={k}><code>{block.text}</code></pre>
        if (block.type === 'heading') return block.level <= 3 ? <h3 key={k}>{inline(block.text)}</h3> : <h4 key={k}>{inline(block.text)}</h4>
        if (block.type === 'quote') return <blockquote key={k}><p>{inline(block.text)}</p></blockquote>
        if (block.type === 'ol') return <ol key={k}>{block.items.map((item, j) => <li key={j}>{inline(item)}</li>)}</ol>
        if (block.type === 'ul') return <ul key={k}>{block.items.map((item, j) => <li key={j}>{inline(item)}</li>)}</ul>
        if (block.type === 'table') {
          return (
            <table key={k}>
              <thead><tr>{block.head.map((h, j) => <th key={j}>{inline(h)}</th>)}</tr></thead>
              <tbody>{block.rows.map((row, r) => <tr key={r}>{row.map((c, j) => <td key={j}>{inline(c)}</td>)}</tr>)}</tbody>
            </table>
          )
        }
        return <p key={k}>{inline(block.text)}</p>
      })}
    </div>
  )
}
