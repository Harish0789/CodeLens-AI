// Draws a graph that a program stores as an adjacency structure:
//   {'A': ['B', 'C']}              plain neighbours
//   {'A': [('B', 2), ('C', 5)]}    neighbours with edge costs
//   {'A': {'B': 2, 'C': 5}}        the same, as nested dictionaries
// Nodes are laid out in levels by distance from the start node, the way a
// search tree is usually drawn on the board.

const label = (repr) => repr.replace(/^['"]|['"]$/g, '')

// -> { nodes: [repr], edges: [{ from, to, weight }] } or null when the value is not a graph
export function asGraph(value) {
  if (!value || !value.entries || value.entries.length < 1 || value.entries.length > 24) return null
  if (value.entries.some(([k]) => k.items || k.entries)) return null
  const keys = new Set(value.entries.map(([k]) => k.r))
  const edges = []
  for (const [k, v] of value.entries) {
    if (v.entries) {
      for (const [to, w] of v.entries) edges.push({ from: k.r, to: to.r, weight: w.r })
    } else if (v.items) {
      for (const item of v.items) {
        if (item.items && item.items.length === 2 && !item.items[0].items) {
          edges.push({ from: k.r, to: item.items[0].r, weight: item.items[1].r })
        } else if (!item.items && !item.entries && !item.attrs) {
          edges.push({ from: k.r, to: item.r, weight: null })
        } else return null
      }
    } else return null
  }
  // the neighbours have to be nodes of the same graph: at least one of them is itself a key
  // (a node that is only ever a neighbour, such as the sink of a directed graph, is still drawn)
  const targets = new Set(edges.map((e) => e.to))
  if (!edges.length || ![...targets].some((t) => keys.has(t))) return null
  const nodes = [...keys, ...[...targets].filter((t) => !keys.has(t)).sort()]
  return nodes.length <= 24 ? { nodes, edges } : null
}

function layout(graph, root) {
  const next = new Map(graph.nodes.map((n) => [n, new Set()]))
  graph.edges.forEach(({ from, to }) => { next.get(from).add(to); next.get(to).add(from) })
  const level = new Map()
  const order = []
  const visit = (start) => {
    level.set(start, order.length ? Math.max(...level.values()) + 1 : 0)
    const queue = [start]
    while (queue.length) {
      const node = queue.shift()
      order.push(node)
      for (const other of next.get(node)) {
        if (!level.has(other)) { level.set(other, level.get(node) + 1); queue.push(other) }
      }
    }
  }
  visit(graph.nodes.includes(root) ? root : graph.nodes[0])
  graph.nodes.forEach((n) => { if (!level.has(n)) visit(n) })

  const rows = []
  order.forEach((n) => { (rows[level.get(n)] ||= []).push(n) })
  const width = Math.max(240, Math.max(...rows.map((r) => r.length)) * 78)
  const pos = {}
  rows.forEach((row, depth) => {
    // keep children roughly under their parents to avoid crossing edges
    if (depth > 0) {
      const anchor = (n) => {
        const parents = [...next.get(n)].filter((p) => level.get(p) === depth - 1)
        return parents.length ? parents.reduce((sum, p) => sum + pos[p][0], 0) / parents.length : width / 2
      }
      row.sort((a, b) => anchor(a) - anchor(b))
    }
    row.forEach((n, i) => { pos[n] = [((i + 1) * width) / (row.length + 1), 34 + depth * 74] })
  })
  return { pos, width, height: 68 + (rows.length - 1) * 74 }
}

export default function GraphDrawing({ value, marks = {}, graph: given }) {
  const graph = given || asGraph(value)
  if (!graph) return null
  const { pos, width, height } = layout(graph, marks.start)
  const has = new Set(graph.edges.map((e) => `${e.from}>${e.to}`))
  const drawn = new Set()
  const R = 17
  return (
    <svg className="graph" viewBox={`0 0 ${width} ${height}`} style={{ width, maxWidth: '100%' }} role="img"
      aria-label={`Graph with ${graph.nodes.length} nodes and ${graph.edges.length} edges`}>
      <defs>
        <marker id="gd-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
          <path d="M0 0 10 5 0 10z" className="graph-arrow" />
        </marker>
      </defs>
      {graph.edges.map((edge, i) => {
        const both = has.has(`${edge.to}>${edge.from}`)
        const id = both ? [edge.from, edge.to].sort().join('|') : `${edge.from}>${edge.to}`
        if (drawn.has(id) || edge.from === edge.to) return null
        drawn.add(id)
        const [x1, y1] = pos[edge.from]
        const [x2, y2] = pos[edge.to]
        const len = Math.hypot(x2 - x1, y2 - y1) || 1
        const ux = (x2 - x1) / len
        const uy = (y2 - y1) / len
        const mx = (x1 + x2) / 2
        const my = (y1 + y2) / 2
        return (
          <g key={i}>
            <line x1={x1 + ux * R} y1={y1 + uy * R} x2={x2 - ux * (R + 2)} y2={y2 - uy * (R + 2)} className="graph-edge"
              markerEnd={both ? undefined : 'url(#gd-arrow)'} />
            {edge.weight != null && (
              <>
                <rect x={mx - 9 - uy * 9} y={my - 8 + ux * 9} width="18" height="15" rx="4" className="graph-weight-bg" />
                <text x={mx - uy * 9} y={my + 4 + ux * 9} textAnchor="middle" className="graph-weight">{edge.weight}</text>
              </>
            )}
          </g>
        )
      })}
      {graph.nodes.map((node) => {
        const kind = node === marks.start ? 'start' : node === marks.goal ? 'goal' : ''
        return (
          <g key={node}>
            <circle cx={pos[node][0]} cy={pos[node][1]} r={R} className={`graph-node ${kind}`} />
            <text x={pos[node][0]} y={pos[node][1] + 4.5} textAnchor="middle" className="graph-label">{String(graph.labels?.[node] ?? label(node)).slice(0, 5)}</text>
          </g>
        )
      })}
    </svg>
  )
}
