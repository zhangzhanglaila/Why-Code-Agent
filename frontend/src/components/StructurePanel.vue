<script setup lang="ts">
import { computed } from 'vue'
import type { StructureNode, StructureStep } from '../api/analysis'

const props = defineProps<{
  structure: StructureStep[]
  step: number
}>()

// The structure list only has entries for steps that hold user objects, so
// at a replay position use the last entry that has already happened.
const entry = computed<StructureStep | null>(() => {
  const list = props.structure || []
  let found: StructureStep | null = null
  for (const e of list) {
    if (e.step <= props.step) found = e
    else break
  }
  return found || list[0] || null
})

const nodeMap = computed(() => {
  const m = new Map<number, StructureNode>()
  for (const n of entry.value?.nodes || []) m.set(n.id, n)
  return m
})

const changedNodes = computed(() => new Set(entry.value?.changed_nodes || []))
const changedEdges = computed(() => {
  const s = new Set<string>()
  for (const [from, attr, to] of entry.value?.changed_edges || []) s.add(`${from}:${attr}:${to}`)
  return s
})

interface Edge { from: number; to: number; attr: string }

// Lay nodes out left to right the way the picture reads: start at root
// objects (nothing points at them) and follow pointer attributes. Cycles
// and disconnected objects are appended when no unvisited root remains.
const layout = computed(() => {
  const nodes = entry.value?.nodes || []
  const edges: Edge[] = []
  const pointedAt = new Set<number>()
  for (const n of nodes) {
    for (const [attr, target] of Object.entries(n.refs || {})) {
      if (nodeMap.value.has(target)) {
        edges.push({ from: n.id, to: target, attr })
        pointedAt.add(target)
      }
    }
  }
  const ordered: StructureNode[] = []
  const seen = new Set<number>()
  const queue = nodes.filter(n => !pointedAt.has(n.id)).map(n => n.id)
  while (queue.length || seen.size < nodes.length) {
    if (!queue.length) {
      const next = nodes.find(n => !seen.has(n.id))
      if (!next) break
      queue.push(next.id)
    }
    const id = queue.shift() as number
    if (seen.has(id)) continue
    const node = nodeMap.value.get(id)
    if (!node) continue
    seen.add(id)
    ordered.push(node)
    for (const e of edges) {
      if (e.from === id && !seen.has(e.to)) queue.push(e.to)
    }
  }
  return { ordered, edges }
})

const pointerVars = computed(() => {
  const out: { name: string; target: number; label: string }[] = []
  for (const [name, id] of Object.entries(entry.value?.bindings || {})) {
    const node = nodeMap.value.get(id)
    if (node) out.push({ name, target: id, label: node.label })
  }
  return out
})

function isEdgeChanged(e: Edge): boolean {
  return changedEdges.value.has(`${e.from}:${e.attr}:${e.to}`)
}

function varNamesForNode(id: number): string[] {
  return pointerVars.value.filter(p => p.target === id).map(p => p.name)
}

function edgesBetween(a: number, b: number): Edge[] {
  return layout.value.edges.filter(e => (e.from === a && e.to === b) || (e.from === b && e.to === a))
}

// Pointers that don't run between neighbours in the strip (trees, cycles).
function isAdjacentEdge(e: Edge): boolean {
  const order = layout.value.ordered
  const i = order.findIndex(n => n.id === e.from)
  const j = order.findIndex(n => n.id === e.to)
  return Math.abs(i - j) === 1
}
const extraEdges = computed(() => layout.value.edges.filter(e => !isAdjacentEdge(e)))
</script>

<template>
  <div v-if="entry" class="structure-panel">
    <div class="structure-header">
      <span class="structure-icon">🧱</span>
      <span class="structure-title">对象和指针</span>
      <span class="structure-sub">这些对象在内存里谁连着谁</span>
    </div>

    <div class="structure-vars">
      <span class="vars-label">现在指着：</span>
      <span v-for="p in pointerVars" :key="p.name" class="var-binding">
        <span class="var-name">{{ p.name }}</span>
        <span class="var-arrow">→</span>
        <span class="var-target">{{ p.label }}</span>
      </span>
    </div>

    <div class="structure-graph">
      <div class="node-strip">
        <template v-for="(node, i) in layout.ordered" :key="node.id">
          <div class="obj-node" :class="{ changed: changedNodes.has(node.id) }">
            <div class="obj-title">{{ node.type }}</div>
            <div class="obj-label">{{ node.label }}</div>
            <div v-for="v in varNamesForNode(node.id)" :key="v" class="obj-holder">
              <span class="holder-dot" />{{ v }}
            </div>
          </div>
          <div v-if="i < layout.ordered.length - 1" class="node-gap">
            <span
              v-for="e in edgesBetween(node.id, layout.ordered[i + 1].id)"
              :key="`${e.from}:${e.attr}:${e.to}`"
              class="edge"
              :class="{ changed: isEdgeChanged(e), back: e.from !== node.id }"
              :title="`${nodeMap.get(e.from)?.label}.${e.attr} → ${nodeMap.get(e.to)?.label}`"
            >
              <span class="edge-label">{{ e.attr }}</span>
              <span class="edge-line">{{ e.from === node.id ? '──▶' : '◀──' }}</span>
            </span>
          </div>
        </template>
      </div>

      <div v-if="extraEdges.length" class="extra-edges">
        <span
          v-for="e in extraEdges"
          :key="`${e.from}:${e.attr}:${e.to}`"
          class="extra-edge"
          :class="{ changed: isEdgeChanged(e) }"
        >
          {{ nodeMap.get(e.from)?.label }}<span class="edge-attr">.{{ e.attr }}</span> → {{ nodeMap.get(e.to)?.label }}
        </span>
      </div>
    </div>
  </div>
</template>

<style scoped>
.structure-panel {
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--bg-card);
  padding: 10px 12px;
}

.structure-header {
  display: flex;
  align-items: baseline;
  gap: 8px;
  margin-bottom: 8px;
}

.structure-title {
  font-weight: 800;
  color: var(--text);
}

.structure-sub {
  color: var(--text-muted);
  font-size: 13px;
}

.structure-vars {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 10px;
  font-size: 13px;
}

.vars-label {
  color: var(--text-muted);
  font-weight: 600;
}

.var-binding {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 1px 8px;
  border-radius: 999px;
  background: #eff6ff;
  border: 1px solid #bfdbfe;
  color: #1d4ed8;
  font-family: 'Cascadia Code', 'Fira Code', monospace;
  font-weight: 600;
}

.var-arrow { opacity: 0.6; }
.var-target { font-weight: 700; }

.structure-graph {
  overflow-x: auto;
  padding-bottom: 2px;
}

.node-strip {
  display: flex;
  align-items: center;
  min-width: max-content;
}

.obj-node {
  min-width: 84px;
  border: 1.5px solid var(--border-strong);
  border-radius: 8px;
  background: var(--bg-elevated);
  padding: 6px 10px;
  transition: border-color 0.2s, background 0.2s, box-shadow 0.2s;
}

.obj-node.changed {
  border-color: var(--primary);
  background: var(--primary-soft);
  box-shadow: 0 0 0 3px rgba(225, 29, 72, 0.12);
}

.obj-title {
  font-size: 12px;
  font-weight: 700;
  color: var(--text-muted);
  margin-bottom: 2px;
}

.obj-label {
  font-family: 'Cascadia Code', 'Fira Code', monospace;
  font-size: 14px;
  font-weight: 700;
  color: var(--text);
}

.obj-holder {
  display: flex;
  align-items: center;
  gap: 4px;
  margin-top: 4px;
  padding-top: 4px;
  border-top: 1px dashed var(--border);
  font-size: 12px;
  font-weight: 700;
  color: #1d4ed8;
  font-family: 'Cascadia Code', 'Fira Code', monospace;
}

.holder-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: #2563eb;
}

.node-gap {
  display: flex;
  align-items: center;
  justify-content: center;
  min-width: 46px;
}

.edge {
  display: inline-flex;
  flex-direction: column;
  align-items: center;
  color: #64748b;
  font-family: 'Cascadia Code', 'Fira Code', monospace;
  font-size: 12px;
  line-height: 1.1;
  padding: 0 4px;
}

.edge.changed {
  color: var(--primary);
  font-weight: 700;
}

.edge-label { font-size: 11px; }
.edge-line { font-size: 14px; letter-spacing: -1px; }

.extra-edges {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
}

.extra-edge {
  font-size: 12px;
  font-family: 'Cascadia Code', 'Fira Code', monospace;
  background: var(--bg-elevated);
  border: 1px solid var(--border);
  border-radius: 4px;
  padding: 1px 6px;
  color: var(--text-dim);
}

.extra-edge.changed {
  border-color: var(--primary);
  color: var(--primary);
  font-weight: 700;
}

.edge-attr { color: var(--text-muted); }
</style>
