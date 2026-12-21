// Works out what a traced value *is* from its shape: a chain of linked nodes, a
// binary tree, a tree whose nodes keep a list of children... No naming
// convention is required. A node is recognised by the fact that it points at
// other objects of its own class; attribute names are only a hint for the
// cases the shape cannot decide (an empty child, which side is "left").

const LINK = /^(next|nxt|next_?node|link|succ|successor|rest|following)$/i
const BACK = /^(prev|previous|prv|prev_?node|back|parent|par|up|pred|predecessor)$/i
const LEFT = /^(left|l|lc|lt|lft|l_?child|left_?(child|node|tree)|llink|smaller)$/i
const RIGHT = /^(right|r|rc|rt|rgt|r_?child|right_?(child|node|tree)|rlink|larger)$/i
const KIDS = /^(children|childs|kids|child_?nodes|subtrees|branches|sons)$/i
const PAYLOAD = /^(val|value|data|key|item|info|name|label|char|ch|id|elem|element|num|number|text|word)$/i

const strip = (repr) => repr.replace(/^['"]|['"]$/g, '')
const isNone = (v) => Boolean(v) && v.t === 'NoneType'
const linkName = (name) => LINK.test(name) || LEFT.test(name) || RIGHT.test(name)

// An object, or a dictionary used as a record ({"value": 8, "left": {...}}), as a list of fields.
function record(value) {
  if (!value) return null
  if (value.attrs) return { cls: value.cls, fields: Object.entries(value.attrs) }
  if (value.entries && value.entries.length && value.entries.length <= 8
    && value.entries.every(([k]) => k.t === 'str')) {
    const fields = value.entries.map(([k, v]) => [strip(k.r), v])
    // a dictionary only counts as a node when it has a field that says so
    if (fields.some(([name]) => linkName(name) || KIDS.test(name))) return { cls: 'dict', fields }
  }
  return null
}

function sameKind(v, rec) {
  if (!v) return false
  if (rec.cls === 'dict') return Boolean(v.entries) || (v.t === 'dict' && v.ref)
  return v.t === 'object' && v.cls === rec.cls
}

// -> { kind: 'linked', link, back } | { kind: 'binary', left, right } | { kind: 'tree', kids } | null
export function shapeOf(value) {
  const rec = record(value)
  if (!rec) return null
  const kids = rec.fields.find(([name, v]) => {
    if (v.items && v.t !== 'set' && v.t !== 'frozenset') {
      return v.items.length ? v.items.every((x) => sameKind(x, rec)) : KIDS.test(name)
    }
    if (v.entries && rec.cls !== 'dict') {
      return v.entries.length ? v.entries.every(([, x]) => sameKind(x, rec)) : KIDS.test(name)
    }
    return false
  })
  if (kids) return { kind: 'tree', kids: kids[0], cls: rec.cls }

  const pointers = rec.fields.filter(([name, v]) => sameKind(v, rec) || (isNone(v) && (linkName(name) || BACK.test(name))))
  // a pointer back to something already drawn (prev, parent) is not a way forward
  let forward = pointers.filter(([name, v]) => !BACK.test(name) && !(v.ref && !v.cut))
  if (!forward.length) forward = pointers.filter(([name]) => !BACK.test(name))
  const back = pointers.find(([name]) => !forward.some(([f]) => f === name))
  if (forward.length >= 2) {
    const names = forward.map(([name]) => name)
    const left = names.find((n) => LEFT.test(n)) || names.find((n) => !RIGHT.test(n)) || names[0]
    const right = names.find((n) => n !== left && RIGHT.test(n)) || names.find((n) => n !== left)
    return { kind: 'binary', left, right, cls: rec.cls }
  }
  if (forward.length === 1) {
    const only = forward[0][0]
    // a tree node seen before its other child exists (or while it is still being built)
    if (LEFT.test(only) || RIGHT.test(only)) {
      return { kind: 'binary', left: LEFT.test(only) ? only : '', right: RIGHT.test(only) ? only : '', cls: rec.cls }
    }
    return { kind: 'linked', link: only, back: back ? back[0] : null, cls: rec.cls }
  }
  return null
}

// Objects of one class that point at each other in loops, or share a node: a graph, not a tree.
// -> { nodes: [id], labels: { id: text }, edges: [{ from, to, weight }] } or null
export function webOf(value) {
  const shape = shapeOf(value)
  if (!shape || shape.kind === 'linked') return null
  const cls = value.cls
  const labels = {}
  const edges = []
  let tangled = false
  const skip = shape.kind === 'tree' ? [shape.kids] : [shape.left, shape.right]
  const walk = (node) => {
    if (labels[node.id] !== undefined) { tangled = true; return }
    labels[node.id] = payload(node, skip)
    if (Object.keys(labels).length > 40) return
    for (const [name, attr] of Object.entries(node.attrs || {})) {
      const others = [attr, ...(attr.items || []), ...(attr.entries || []).map(([, v]) => v)]
      others.forEach((other) => {
        if (!other || other.t !== 'object' || other.cls !== cls) return
        edges.push({ from: String(node.id), to: String(other.id), weight: null, via: name })
        if (other.ref && !other.cut) tangled = true
        else if (other.attrs) walk(other)
      })
    }
  }
  if (!value.attrs) return null
  walk(value)
  const known = edges.filter((e) => labels[e.to] !== undefined)
  return tangled && Object.keys(labels).length >= 2 ? { nodes: Object.keys(labels), labels, edges: known } : null
}

// What a node holds, as short text: its one data field, or a well-known one, or all of them.
function payload(value, skip) {
  const rec = record(value)
  if (!rec) return value?.r ?? ''
  const fields = rec.fields.filter(([name, v]) => !skip.includes(name) && !BACK.test(name)
    && !(v.t === 'object' && v.cls === rec.cls) && v.t !== 'function')
  if (fields.length === 1) return strip(fields[0][1].r)
  const known = fields.find(([name]) => PAYLOAD.test(name))
  if (known) return strip(known[1].r)
  if (!fields.length) return rec.cls
  return fields.slice(0, 3).map(([name, v]) => `${name}=${strip(v.r)}`).join(' ')
}

const field = (value, name) => {
  if (!name) return undefined
  if (value.attrs) return value.attrs[name]
  const hit = (value.entries || []).find(([k]) => strip(k.r) === name)
  return hit ? hit[1] : undefined
}

// -> { nodes: [{ id, label }], end: 'none' | 'cycle' | 'more', doubly }
export function chainOf(value, shape, limit = 40) {
  const nodes = []
  let node = value
  let end = 'none'
  let nothing = 'None'      // how this language writes "no node": None, NULL, nullptr, null
  while (node && record(node)) {
    if (nodes.length >= limit) { end = 'more'; break }
    nodes.push({ id: node.id, label: payload(node, [shape.link]) })
    const next = field(node, shape.link)
    if (next && next.ref) { end = next.cut ? 'more' : 'cycle'; break }
    if (next && isNone(next) && next.r) nothing = next.r
    node = next
  }
  return { nodes, end, nothing, doubly: Boolean(shape.back) }
}

// -> { id, label, children: [node | null], edges?: [text], more?: true }
export function treeOf(value, shape, budget = { left: 120 }) {
  if (!value || isNone(value)) return null
  if (value.ref || !record(value)) return { id: value.id, label: value.cut ? '…' : '↺', children: [], more: true }
  budget.left -= 1
  const node = { id: value.id, children: [] }
  if (shape.kind === 'binary') {
    node.label = payload(value, [shape.left, shape.right])
    if (budget.left > 0) {
      node.children = [treeOf(field(value, shape.left), shape, budget), treeOf(field(value, shape.right), shape, budget)]
      node.binary = true
    }
    return node
  }
  node.label = payload(value, [shape.kids])
  const kids = field(value, shape.kids)
  if (kids?.items) {
    node.children = kids.items.slice(0, budget.left > 0 ? 12 : 0).map((k) => treeOf(k, shape, budget))
  } else if (kids?.entries) {  // a trie: children stored under the letter that leads to them
    const shown = kids.entries.slice(0, budget.left > 0 ? 12 : 0)
    node.children = shown.map(([, k]) => treeOf(k, shape, budget))
    node.edges = shown.map(([k]) => strip(k.r))
  }
  return node
}

// A list seen as a binary heap: the children of position i are at 2i+1 and 2i+2.
export function heapTree(value, limit = 31) {
  if (!value?.items?.length) return null
  const items = value.items.slice(0, limit)
  const build = (i) => (i >= items.length ? null : {
    id: `h${i}`, label: strip(items[i].r), sub: String(i), binary: true, children: [build(2 * i + 1), build(2 * i + 2)],
  })
  return build(0)
}

export function measure(tree) {
  let count = 0
  let height = 0
  const walk = (node, depth) => {
    if (!node) return
    count += 1
    height = Math.max(height, depth)
    node.children.forEach((child) => walk(child, depth + 1))
  }
  walk(tree, 1)
  return { count, height }
}

// One line that names the structure, for captions.
export function describeShape(value) {
  const shape = shapeOf(value)
  if (!shape) return null
  const web = webOf(value)
  if (web) return `graph of ${web.nodes.length} linked objects`
  if (shape.kind === 'linked') {
    const chain = chainOf(value, shape)
    const many = `${chain.nodes.length}${chain.end === 'more' ? '+' : ''} node${chain.nodes.length === 1 ? '' : 's'}`
    return `${chain.end === 'cycle' ? 'circular ' : ''}${chain.doubly ? 'doubly ' : ''}linked list, ${many}`
  }
  const { count, height } = measure(treeOf(value, shape))
  return `${shape.kind === 'binary' ? 'binary tree' : 'tree'}, ${count} node${count === 1 ? '' : 's'}, height ${height}`
}

// The structure a variable holds: the value itself, or what one of its attributes points at
// (a LinkedList object's `head`, a BST object's `root`).
export function innerShape(value) {
  if (!value || value.ref) return null
  const own = shapeOf(value)
  if (own) return { value, shape: own, path: '' }
  for (const [name, v] of Object.entries(value.attrs || {})) {
    const shape = v && !v.ref ? shapeOf(v) : null
    if (shape) return { value: v, shape, path: `.${name}` }
  }
  return null
}

export function nodeIds(value, into = new Set(), budget = { left: 800 }) {
  if (!value || budget.left <= 0) return into
  budget.left -= 1
  if (value.id != null) into.add(value.id)
  Object.values(value.attrs || {}).forEach((v) => nodeIds(v, into, budget))
  ;(value.items || []).forEach((v) => nodeIds(v, into, budget))
  ;(value.entries || []).forEach(([, v]) => nodeIds(v, into, budget))
  return into
}

// Short text for places with no room for a drawing (a table cell, a tooltip).
export function shapeText(value) {
  const shape = shapeOf(value)
  if (!shape) return null
  if (shape.kind === 'linked') {
    const chain = chainOf(value, shape, 12)
    const tail = chain.end === 'none' ? chain.nothing : chain.end === 'cycle' ? '↺' : '…'
    return [...chain.nodes.map((n) => n.label), tail].join(chain.doubly ? ' ⇄ ' : ' → ')
  }
  return null
}
