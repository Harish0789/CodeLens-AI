// Control-flow diagram. The backend emits Mermaid text whose node ids encode
// the source line (n<line>), so the node of the line that just executed can
// be highlighted while stepping. Mermaid is loaded only when a chart is shown.
import { useEffect, useRef, useState } from 'react'
import { useApp } from '../store.jsx'

let loader = null
let counter = 0

function loadMermaid() {
  loader ||= import('mermaid').then((mod) => mod.default)
  return loader
}

export default function FlowChart({ line = null }) {
  const { analysis, dark } = useApp()
  const host = useRef(null)
  const [problem, setProblem] = useState('')
  const [drawn, setDrawn] = useState(0)
  const source = analysis?.flow?.mermaid

  useEffect(() => {
    if (!source) return undefined
    let cancelled = false
    setProblem('')
    loadMermaid().then(async (mermaid) => {
      mermaid.initialize({
        startOnLoad: false, securityLevel: 'strict', theme: 'base',
        flowchart: { htmlLabels: false, curve: 'basis', padding: 10 },
        themeVariables: dark
          ? { primaryColor: '#2c2019', primaryTextColor: '#f4ebe4', primaryBorderColor: '#6b5244', lineColor: '#a58d7e', fontFamily: 'Inter, sans-serif', fontSize: '13px', clusterBkg: '#211813', clusterBorder: '#4a372c' }
          : { primaryColor: '#ffffff', primaryTextColor: '#2a1b14', primaryBorderColor: '#d8c6b8', lineColor: '#a08a7b', fontFamily: 'Inter, sans-serif', fontSize: '13px', clusterBkg: '#fbf7f3', clusterBorder: '#e6d8cc' },
      })
      try {
        counter += 1
        const { svg } = await mermaid.render(`flow-${counter}`, source)
        if (!cancelled && host.current) {
          host.current.innerHTML = svg
          // Draw at natural size and let the box scroll, instead of shrinking wide charts.
          const drawing = host.current.querySelector('svg')
          const box = drawing?.viewBox?.baseVal
          if (box?.width) {
            drawing.style.maxWidth = 'none'
            drawing.style.width = `${Math.round(box.width)}px`
            drawing.removeAttribute('height')
          }
          setDrawn((n) => n + 1)
        }
      } catch (err) {
        if (!cancelled) setProblem(String(err?.message || err))
      }
    }).catch((err) => { if (!cancelled) setProblem(String(err?.message || err)) })
    return () => { cancelled = true }
  }, [source, dark])

  useEffect(() => {
    const root = host.current
    if (!root) return
    root.querySelectorAll('.active-node').forEach((el) => el.classList.remove('active-node'))
    if (line == null) return
    const pattern = new RegExp(`(^|-)n${line}(_\\d+)?(-\\d+)?$`)
    const hit = [...root.querySelectorAll('g.node')].find((el) => pattern.test(el.id))
    if (hit) {
      hit.classList.add('active-node')
      hit.scrollIntoView({ block: 'nearest', inline: 'nearest' })
    }
  }, [line, drawn])

  if (!analysis || analysis.language !== 'python') return <div className="empty">The flowchart is built from the Python syntax tree.</div>
  if (!analysis.ok) return <div className="empty">Fix the syntax error first - a flowchart needs code that parses.</div>
  if (problem) return <div className="empty">The diagram could not be drawn: {problem}</div>
  return (
    <>
      {analysis.flow.too_large && <div className="banner" style={{ marginBottom: 10 }}>This program is large, so only the first part of its control flow is drawn.</div>}
      <div className="flow" ref={host} aria-label="Control-flow diagram" />
    </>
  )
}
