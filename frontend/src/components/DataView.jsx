// Visualization Engine - data-structure views.
// Each serialized value from the trace is drawn in the form that matches its
// shape: arrays as indexed cells, 2-D lists as a grid, dictionaries as tables,
// adjacency lists as graphs, linked nodes as a chain, tree nodes as a tree.
// The shape is read from the value itself (see structures.js), so a learner's
// own classes are drawn the same way as the bundled examples.
import { ArrowLeftRight, ArrowRight } from 'lucide-react'
import GraphDrawing, { asGraph } from './GraphDrawing.jsx'
import TreeDrawing from './TreeDrawing.jsx'
import { chainOf, describeShape, heapTree, innerShape, measure, nodeIds, shapeOf, treeOf, webOf } from './structures.js'

const SCALAR = new Set(['int', 'float', 'str', 'bool', 'NoneType', 'complex', 'bytes',
  'char', 'pointer', 'enum', 'file', 'unknown', 'long', 'double', 'short', 'byte', 'number', 'undefined', 'bigint', 'symbol'])
const isScalar = (v) => v && !v.items && !v.entries && !v.attrs
const isSeq = (v) => v && Array.isArray(v.items)
export const isStructure = (v) => Boolean(v) && Boolean(v.items || v.entries || v.attrs) && !v.ref

function Scalar({ value }) {
  return <span className="mono" title={value.t}>{value.r}</span>
}

function ArrayView({ value, prev }) {
  if (!value.items.length) return <span className="mono muted">empty {value.t}</span>
  return (
    <div className="array">
      {value.items.map((item, i) => {
        const before = prev?.items?.[i]
        const changed = prev && (!before || before.r !== item.r)
        return (
          <div key={i} className={`cell ${changed ? 'changed' : ''}`}>
            <div className="box">{isScalar(item) ? item.r : <Nested value={item} />}</div>
            <div className="idx">{i}</div>
          </div>
        )
      })}
      {value.len > value.items.length && <div className="cell"><div className="box">… +{value.len - value.items.length}</div></div>}
    </div>
  )
}

function MatrixView({ value, prev }) {
  const width = Math.max(...value.items.map((row) => row.items.length))
  return (
    <table className="matrix">
      <thead><tr><th />{Array.from({ length: width }, (_, c) => <th key={c}>{c}</th>)}</tr></thead>
      <tbody>
        {value.items.map((row, r) => (
          <tr key={r}>
            <th>{r}</th>
            {row.items.map((item, c) => {
              const before = prev?.items?.[r]?.items?.[c]
              return <td key={c} className={prev && (!before || before.r !== item.r) ? 'changed' : ''}>{item.r}</td>
            })}
          </tr>
        ))}
      </tbody>
    </table>
  )
}

function DictView({ value, prev }) {
  if (!value.entries.length) return <span className="mono muted">empty {value.t}</span>
  const before = new Map((prev?.entries || []).map(([k, v]) => [k.r, v.r]))
  return (
    <div className="row" style={{ alignItems: 'flex-start', gap: 18 }}>
      <table className="kv">
        <tbody>
          {value.entries.map(([k, v], i) => (
            <tr key={i} className={prev && before.get(k.r) !== v.r ? 'changed' : ''}>
              <td>{k.r}</td>
              <td>{isScalar(v) ? v.r : <Nested value={v} />}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {asGraph(value) && <GraphDrawing value={value} />}
    </div>
  )
}

function LinkedView({ value, prev, shape, pointers }) {
  const chain = chainOf(value, shape)
  const prevShape = prev && shapeOf(prev)
  const seen = prevShape?.kind === 'linked' ? new Map(chainOf(prev, prevShape).nodes.map((n) => [n.id, n.label])) : null
  const Arrow = chain.doubly ? ArrowLeftRight : ArrowRight
  return (
    <div className="nodes">
      {chain.nodes.map((n, i) => {
        const fresh = seen && !seen.has(n.id)
        const edited = seen && seen.has(n.id) && seen.get(n.id) !== n.label
        return (
          <span key={n.id ?? i} className="row" style={{ gap: 6, flexWrap: 'nowrap' }}>
            <span className={`node ${fresh ? 'fresh' : edited ? 'edited' : ''}`}>
              {pointers?.has(n.id) ? <small className="ptr">{pointers.get(n.id).join(', ')} ▾</small> : i === 0 && <small>first</small>}
              {n.label}
            </span>
            <Arrow size={15} className="arrow" />
          </span>
        )
      })}
      <span className="mono muted">{chain.end === 'none' ? chain.nothing : chain.end === 'cycle' ? '↺ back to an earlier node' : '… more nodes'}</span>
    </div>
  )
}

function ShapeView({ value, prev, shape, compact, pointers }) {
  if (shape.kind === 'linked') return <LinkedView value={value} prev={prev} shape={shape} pointers={pointers} />
  const web = webOf(value)   // objects linked in loops are a graph: drawn as one, each object once
  if (web) return <GraphDrawing graph={web} />
  const prevShape = prev && shapeOf(prev)
  return (
    <TreeDrawing tree={treeOf(value, shape)} compact={compact} pointers={pointers}
      prev={prevShape && prevShape.kind === shape.kind ? treeOf(prev, prevShape) : null} />
  )
}

// An object that is not itself a node: its plain fields in a small table, and any
// structure it holds (a list's `head`, a tree's `root`, a stack's `items`) drawn below.
function ObjectView({ value, prev, depth, pointers }) {
  const entries = Object.entries(value.attrs)
  if (!entries.length) return <span className="mono muted">{value.cls} (no attributes)</span>
  const drawn = depth < 2 ? entries.filter(([, v]) => isStructure(v)) : []
  const plain = entries.filter(([name]) => !drawn.some(([d]) => d === name))
  return (
    <div className="object">
      {plain.length > 0 && (
        <table className="kv">
          <tbody>
            {plain.map(([name, v]) => (
              <tr key={name} className={prev?.attrs && prev.attrs[name]?.r !== v.r ? 'changed' : ''}>
                <td>.{name}</td>
                <td>{isScalar(v) ? v.r : <Nested value={v} />}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {drawn.map(([name, v]) => (
        <div key={name} className="part">
          <div className="part-name">.{name}<span>{describe(v)}</span></div>
          <Structure value={v} prev={prev?.attrs?.[name]} depth={depth + 1} pointers={pointers} />
        </div>
      ))}
    </div>
  )
}

// A structure the agent was taught (see backend/app/agents/learning.py): the card says which
// attribute holds the items and how to draw them.
export function LearnedView({ value, prev, card }) {
  const held = value.attrs?.[card.field]
  if (!held) return <ObjectView value={value} prev={prev} depth={0} />
  const before = prev?.attrs?.[card.field]
  const others = Object.entries(value.attrs).filter(([name, v]) => name !== card.field && isScalar(v))
  const items = held.items || []
  const fresh = (i) => before?.items && (i >= before.items.length || before.items[i].r !== items[i].r)
  let drawing
  if (card.view === 'stack' && held.items) {
    // the top of the stack is drawn at the top
    const order = items.map((item, i) => ({ item, i }))
    if (card.front !== 'start') order.reverse()
    drawing = items.length ? (
      <div className="stack-view">
        {order.map(({ item, i }, k) => (
          <div key={i} className={`slot ${fresh(i) ? 'changed' : ''}`}>
            <span>{item.r}</span>{k === 0 && <small>top</small>}
          </div>
        ))}
      </div>
    ) : <span className="mono muted">empty stack</span>
  } else if (card.view === 'queue' && held.items) {
    const order = items.map((item, i) => ({ item, i }))
    if (card.front === 'end') order.reverse()
    drawing = items.length ? (
      <div className="queue-view">
        <small>front</small>
        {order.map(({ item, i }) => <div key={i} className={`slot ${fresh(i) ? 'changed' : ''}`}>{item.r}</div>)}
        <small>back</small>
      </div>
    ) : <span className="mono muted">empty queue</span>
  } else if (card.view === 'buckets' && held.items) {
    drawing = (
      <table className="kv">
        <tbody>{items.map((bucket, i) => <tr key={i}><td>{i}</td><td>{bucket.r}</td></tr>)}</tbody>
      </table>
    )
  } else {
    drawing = <Structure value={held} prev={before} heap={card.view === 'heap'} depth={1} />
  }
  return (
    <div className="object">
      {drawing}
      {others.length > 0 && (
        <table className="kv">
          <tbody>{others.map(([name, v]) => <tr key={name}><td>.{name}</td><td>{v.r}</td></tr>)}</tbody>
        </table>
      )}
    </div>
  )
}

function Nested({ value }) {
  // containers inside containers are shown compactly to keep the picture readable
  return <span className="mono" title={value.t}>{value.r}</span>
}

// `heap` draws a list as the binary heap it stores, under the array itself.
// `learned` maps a class name to the card the agent was taught for it.
export function Structure({ value, prev, depth = 0, heap = false, compact = false, pointers = null, learned = null }) {
  if (!value) return null
  if (value.ref) return <Scalar value={value} />
  if (value.attrs && learned?.[value.cls]) return <LearnedView value={value} prev={prev} card={learned[value.cls]} />
  const shape = shapeOf(value)
  if (shape) return <ShapeView value={value} prev={prev} shape={shape} compact={compact} pointers={pointers} />
  if (value.t === 'set' || value.t === 'frozenset') {
    return (
      <div className="set">
        <span className="muted">{'{'}</span>
        {value.items.map((item, i) => <span key={i} className="item">{item.r}</span>)}
        <span className="muted">{'}'}</span>
      </div>
    )
  }
  if (isSeq(value)) {
    const matrix = value.items.length > 0 && value.items.length <= 12
      && value.items.every((row) => isSeq(row) && row.items.length > 0 && row.items.length <= 12 && row.items.every(isScalar))
    if (matrix && !heap) return <MatrixView value={value} prev={prev} />
    return (
      <>
        <ArrayView value={value} prev={prev} />
        {heap && value.items.length > 1 && (
          <div className="part">
            <div className="part-name">as a heap<span>the smallest item is at the top; position i has its children at 2i+1 and 2i+2</span></div>
            <TreeDrawing tree={heapTree(value)} prev={prev ? heapTree(prev) : null} compact={compact} />
          </div>
        )}
      </>
    )
  }
  if (value.entries) return <DictView value={value} prev={prev} />
  if (value.attrs) return <ObjectView value={value} prev={prev} depth={depth} pointers={pointers} />
  return <Scalar value={value} />
}

const sizeOf = (inner) => (inner.shape.kind === 'linked' ? chainOf(inner.value, inner.shape).nodes.length
  : measure(treeOf(inner.value, inner.shape)).count)

// Decide what to draw at one step. A list or tree is drawn once: a variable that points into a
// structure already on screen (a `cur` walking it, a `self` that is the same object) is not drawn
// again - its name is written on the node it points to, the way pointers are drawn on a board.
// entries: [{ name, value, ... }] with the innermost frame first.
export function arrange(entries) {
  const sized = entries.map((entry, order) => {
    const inner = innerShape(entry.value)
    return { ...entry, order, inner, size: inner ? sizeOf(inner) : 0 }
  })
  const covered = new Set()
  const keep = new Set()
  const pointers = new Map()
  // biggest first; between equals the outermost variable wins (`tree` rather than `self`)
  const nodes = sized.filter((e) => e.inner).sort((a, b) => b.size - a.size || b.order - a.order)
  for (const entry of nodes) {
    const id = entry.inner.value.id
    if (covered.has(id)) {
      if (!entry.inner.path) pointers.set(id, [...(pointers.get(id) || []), entry.name].slice(0, 4))
      continue
    }
    nodeIds(entry.inner.value, covered)
    keep.add(entry.order)
  }
  // the same list or dictionary seen from two frames (passed as an argument) is drawn once,
  // under the name the running function uses for it
  // ... under the name the program itself gave it (`s`), not the `self` of the method that is running
  const owner = new Map()
  sized.forEach((e) => { if (!e.inner && e.value.id != null) owner.set(e.value.id, e.order) })
  const shown = sized.filter((e) => {
    if (e.inner) return keep.has(e.order)
    if (e.value.attrs && covered.has(e.value.id)) return false   // an object that is a node of a drawing above
    return e.value.id == null || owner.get(e.value.id) === e.order
  })
  return { shown, pointers }
}

export function describe(value, { heap = false, learned = null } = {}) {
  if (value.attrs && learned?.[value.cls]) {
    const card = learned[value.cls]
    const size = value.attrs[card.field]?.len
    return `${card.name}${size != null ? `, ${size} item${size === 1 ? '' : 's'}` : ''} · ${card.card ? 'learned' : 'known by how it behaves'} · class ${value.cls}`
  }
  if (heap && value.items) return `list used as a heap (priority queue), ${value.len} item${value.len === 1 ? '' : 's'}`
  const shape = describeShape(value)
  if (shape) return value.attrs ? `${shape} of ${value.cls}` : shape
  if (value.attrs) {
    // name what the object wraps: "LinkedList · linked list, 5 nodes"
    const inner = Object.values(value.attrs).map((v) => (isStructure(v) ? describeShape(v) : null)).find(Boolean)
    return inner ? `${value.cls} object holding a ${inner}` : `${value.cls} object`
  }
  if (value.entries) return asGraph(value) ? `graph (adjacency list, ${value.len} nodes)` : `${value.t}, ${value.len} keys`
  if (value.items) {
    const grid = value.items.length > 0 && value.items.every((row) => isSeq(row))
    return grid ? `${value.len} × ${value.items[0].items.length} grid` : `${value.t}, ${value.len} items`
  }
  return value.t
}

// The linked lists and trees among a set of variables, biggest first; a pointer into a
// structure that is already shown (a `cur` walking the list) is not drawn a second time.
export function builtStructures(vars, limit = 4) {
  const entries = Object.entries(vars || {}).map(([name, value]) => ({ name, value })).filter((e) => isStructure(e.value))
  return arrange(entries.reverse()).shown.filter((e) => e.inner).slice(0, limit)
}

export function StructureGallery({ vars, limit = 4 }) {
  const items = builtStructures(vars, limit)
  if (!items.length) return null
  return (
    <div className="gallery">
      {items.map(({ name, value }) => (
        <div key={name} className="ds">
          <div className="ds-name">{name}<span>{describe(value)}</span></div>
          <Structure value={value} />
        </div>
      ))}
    </div>
  )
}

export { SCALAR }
