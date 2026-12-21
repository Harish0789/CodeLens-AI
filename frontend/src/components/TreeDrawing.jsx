// Draws a tree the way it is drawn on a board: the root on top, children below,
// a left child to the left of its parent and a right child to the right.
// Used for binary trees, trees with any number of children, tries, and for a
// list viewed as a heap.

// Give every node an x (in columns) and a y (its depth).
function place(root) {
  let column = 0
  const nodes = []
  const walk = (node, depth) => {
    node.depth = depth
    const kids = node.children.filter(Boolean)
    if (node.binary) {
      // in-order numbering keeps a lone left child on the left and a lone right child on the right
      const [left, right] = node.children
      if (left) walk(left, depth + 1)
      node.x = column
      column += 1
      if (right) walk(right, depth + 1)
    } else if (!kids.length) {
      node.x = column
      column += 1
    } else {
      kids.forEach((kid) => walk(kid, depth + 1))
      node.x = (kids[0].x + kids[kids.length - 1].x) / 2
    }
    nodes.push(node)
  }
  walk(root, 0)
  return { nodes, columns: Math.max(column, 1), levels: Math.max(...nodes.map((n) => n.depth)) + 1 }
}

function index(tree, into = new Map()) {
  if (!tree) return into
  into.set(tree.id, tree.label)
  tree.children.forEach((child) => index(child, into))
  return into
}

// `pointers` maps a node id to the variable names that currently point at that node.
export default function TreeDrawing({ tree, prev, compact = false, pointers = null }) {
  if (!tree) return <span className="mono muted">empty tree</span>
  const { nodes, columns, levels } = place(tree)
  const before = prev ? index(prev) : null
  const longest = Math.max(...nodes.map((n) => String(n.label).length))
  const round = longest <= 3
  const scale = compact ? 0.8 : 1
  const R = 17 * scale
  const boxW = round ? R * 2 : Math.min(Math.max(longest * 7.6 + 16, 40), 116) * scale
  const gapX = Math.max(boxW + 12 * scale, (round ? 46 : 58) * scale)
  const gapY = (compact ? 52 : 64) * scale
  const named = pointers ? nodes.filter((n) => pointers.has(n.id)) : []
  const tagRoom = named.length ? Math.max(...named.map((n) => pointers.get(n.id).join(', ').length)) * 6.6 + 14 : 0
  const pad = boxW / 2 + 6
  const width = (columns - 1) * gapX + pad * 2 + tagRoom
  const height = (levels - 1) * gapY + R * 2 + 14 + (named.length ? 10 : 0)
  const px = (n) => pad + n.x * gapX
  const py = (n) => R + 7 + (named.length ? 10 : 0) + n.depth * gapY
  const text = (label) => (String(label).length > 14 ? `${String(label).slice(0, 13)}…` : String(label))

  return (
    <svg className={`tree-draw ${compact ? 'compact' : ''}`} viewBox={`0 0 ${width} ${height}`} style={{ width, maxWidth: '100%' }}
      role="img" aria-label={`Tree with ${nodes.length} nodes and ${levels} levels`}>
      {nodes.map((node) => node.children.map((child, i) => {
        if (!child) return null
        const x1 = px(node)
        const y1 = py(node) + R
        const x2 = px(child)
        const y2 = py(child) - R
        return (
          <g key={`${node.id}-${child.id}`}>
            <line x1={x1} y1={y1} x2={x2} y2={y2} className="tree-edge" />
            {node.edges?.[i] != null && (
              <text x={(x1 + x2) / 2 + (x2 < x1 ? -7 : 7)} y={(y1 + y2) / 2 + 3} textAnchor="middle" className="tree-edge-label">{node.edges[i]}</text>
            )}
          </g>
        )
      }))}
      {nodes.map((node) => {
        const fresh = before && !before.has(node.id)
        const edited = before && before.has(node.id) && before.get(node.id) !== node.label
        const cls = `tree-node ${fresh ? 'fresh' : edited ? 'edited' : ''} ${node.more ? 'more' : ''}`
        return (
          <g key={node.id}>
            {round
              ? <circle cx={px(node)} cy={py(node)} r={R} className={cls} />
              : <rect x={px(node) - boxW / 2} y={py(node) - R} width={boxW} height={R * 2} rx={R * 0.6} className={cls} />}
            <text x={px(node)} y={py(node) + 4.5 * scale} textAnchor="middle" className="tree-label">{text(node.label)}</text>
            {node.sub != null && <text x={px(node) + (round ? R : boxW / 2) + 2} y={py(node) - R + 4} className="tree-sub">{node.sub}</text>}
            {pointers?.has(node.id) && (
              <text x={px(node) + (round ? R : boxW / 2) - 2} y={py(node) - R - 3} className="tree-pointer">◂ {pointers.get(node.id).join(', ')}</text>
            )}
          </g>
        )
      })}
    </svg>
  )
}
