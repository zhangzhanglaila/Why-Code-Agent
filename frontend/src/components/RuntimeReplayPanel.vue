<script setup lang="ts">
import { ref, computed, watch, onUnmounted, nextTick } from 'vue'
import { useAnalysisStore } from '../store/analysisStore'
import StructurePanel from './StructurePanel.vue'

const store = useAnalysisStore()

// ─── Playback state ───────────────────────────────────────────────
const replayStep = ref(0)
const isPlaying = ref(false)
const playSpeed = ref(600)  // ms per step
const isInternal = ref(false)
let timer: ReturnType<typeof setInterval> | null = null

const steps = computed(() => store.timeline || [])
const totalSteps = computed(() => steps.value.length)
const currentStep = computed(() => steps.value[replayStep.value] || null)
const prevStep = computed(() => replayStep.value > 0 ? steps.value[replayStep.value - 1] : null)

// ─── Variable state diff ──────────────────────────────────────────
interface VarChange {
  name: string
  type: 'new' | 'changed' | 'removed' | 'unchanged'
  prevValue: string
  currValue: string
  prevType: string
  currType: string
  flash: boolean  // animate on change
}

// The last value this variable had in the SAME call frame, before the
// current step. Steps carry post-execution snapshots, so the previous
// value lives in an earlier step of the same frame — not necessarily the
// immediately preceding step (a callee's steps may sit in between).
function prevValueInFrame(name: string, callId: number | undefined, beforeIndex: number): { value: string; type: string } | null {
  const list = steps.value
  const cid = callId || 0
  for (let i = beforeIndex - 1; i >= 0; i--) {
    const s = list[i]
    if ((s.call_id || 0) !== cid) continue
    const snap = s.vars?.[name]
    if (snap) return { value: snap.value, type: snap.type || '' }
  }
  return null
}

const varChanges = computed<VarChange[]>(() => {
  const curr = currentStep.value
  if (!curr) return []

  const currVars = curr.vars || {}
  const changedSet = new Set(curr.changed || [])
  const newSet = new Set(curr.new_vars || [])
  const removedSet = new Set<string>(curr.removed || [])
  const changes: VarChange[] = []

  for (const [name, currSnap] of Object.entries(currVars)) {
    const snap = currSnap as any
    // Trust the backend's per-frame diff ("what this line did") rather than
    // re-deriving it from neighbouring snapshots.
    const type: VarChange['type'] = newSet.has(name) ? 'new' : changedSet.has(name) ? 'changed' : 'unchanged'
    const prevSnap = type === 'new' ? null : prevValueInFrame(name, curr.call_id, replayStep.value)
    changes.push({
      name, type,
      prevValue: prevSnap?.value ?? '',
      currValue: snap.value,
      prevType: prevSnap?.type ?? '',
      currType: snap.type || '',
      flash: type !== 'unchanged'
    })
  }

  for (const name of removedSet) {
    if (name in currVars) continue
    const prevSnap = prevValueInFrame(name, curr.call_id, replayStep.value)
    changes.push({
      name, type: 'removed',
      prevValue: prevSnap?.value ?? '', currValue: '',
      prevType: prevSnap?.type ?? '', currType: '',
      flash: true
    })
  }

  // Attribute mutations (`self.count += x`, `n1.next = n2`) do not change the
  // local variable snapshot — show them as their own before → after rows.
  for (const ch of curr.attr_changes || []) {
    changes.push({
      name: ch.path,
      type: ch.old == null ? 'new' : 'changed',
      prevValue: ch.old ?? '',
      currValue: ch.new ?? '',
      prevType: '', currType: '',
      flash: true,
    })
  }

  // Sort: new/changed first, then removed, then unchanged
  return changes.sort((a, b) => {
    const order = { new: 0, changed: 1, removed: 2, unchanged: 3 }
    return (order[a.type] ?? 4) - (order[b.type] ?? 4)
  })
})

// ─── Control flow ─────────────────────────────────────────────────
const lineJumps = computed(() => {
  const curr = currentStep.value
  const prev = prevStep.value
  if (!curr || !prev) return { from: 0, to: curr?.line || 0, isJump: false }

  const fromLine = prev.line || 0
  const toLine = curr.line || 0
  // Jump = not sequential (more than 1 line difference, or backward)
  const isJump = Math.abs(toLine - fromLine) > 1 || toLine < fromLine
  return { from: fromLine, to: toLine, isJump }
})

// ─── Event narration ──────────────────────────────────────────────
const eventNarration = computed(() => {
  const step = currentStep.value
  if (!step) return null
  return {
    type: step.event_type || 'unknown',
    narration: step.narration || '',
  }
})

const TYPE_LABELS: Record<string, string> = {
  int: '整数', float: '小数', str: '文本', list: '列表', dict: '字典',
  set: '集合', tuple: '元组', bool: '真假值', NoneType: '空值',
}

function typeName(t: string): string {
  if (!t) return ''
  return TYPE_LABELS[t] || t
}

const EVENT_LABELS: Record<string, string> = {
  assignment: '赋值', condition: '判断', recursive_call: '递归调用',
  return: '返回', pointer_move: '指针移动', pointer_update: '指针更新',
  list_op: '列表操作', loop: '循环', function_call: '函数调用',
  class_def: '类定义', function_def: '函数定义', pass: '跳过',
  break: '跳出', continue: '继续', unknown: '', raise: '报错',
}

// ─── Detected patterns (what this code is doing, step-span aware) ──
const patterns = computed(() => store.detectedPatterns || [])

// ─── Long traces: key-step jumping ────────────────────────────────
// A 2000-step runaway loop is 10 minutes of playback at 300ms a step and
// each tick reads the same as the last. "关键步" keeps the moments that
// actually teach something: the first step on each line, call/return
// boundaries, returns and raises, the detected patterns' key steps, and a
// sparse sample of value changes so a loop still visibly moves forward.
const KEY_ONLY_HINT_THRESHOLD = 60
const AUTO_KEY_ONLY_THRESHOLD = 600
const keyOnly = ref(false)

const keyPositions = computed<number[]>(() => {
  const list = steps.value
  const n = list.length
  if (!n) return []
  if (n <= KEY_ONLY_HINT_THRESHOLD) return list.map((_, i) => i)
  const picked = new Set<number>([0, n - 1])
  // Calls, returns, raises
  let prevDepth = -1
  const seenLine = new Set<string>()
  for (let i = 0; i < n; i++) {
    const s = list[i]
    const depth = s.depth || 0
    if (depth !== prevDepth) {
      if (i > 0) picked.add(i)
      prevDepth = depth
    }
    const lineKey = `${s.line}\u0000${s.code}`
    if (!seenLine.has(lineKey)) {
      seenLine.add(lineKey)
      picked.add(i)
    }
    if (s.event_type === 'return' || s.event_type === 'raise') picked.add(i)
  }
  // Pattern key steps (already sampled to ≤5 per pattern by the backend)
  for (const p of patterns.value) {
    for (const k of p.key_steps || []) {
      if (k >= 0 && k < n) picked.add(k)
    }
  }
  // Sparse sample of value changes so loops still show progress
  const stride = Math.max(1, Math.floor(n / 25))
  for (let i = 0; i < n; i += stride) {
    const s = list[i]
    if ((s.changed || []).length || (s.new_vars || []).length) picked.add(i)
  }
  return [...picked].sort((a, b) => a - b)
})

const showKeyToggle = computed(() => totalSteps.value > KEY_ONLY_HINT_THRESHOLD)
const keyPositionSet = computed(() => new Set(keyPositions.value))

function nextKeyPosition(dir: 1 | -1): number | null {
  const list = keyPositions.value
  if (!list.length) return null
  if (dir > 0) {
    const next = list.find(p => p > replayStep.value)
    return next ?? list[0]
  }
  const prev = [...list].reverse().find(p => p < replayStep.value)
  return prev ?? list[list.length - 1]
}

function jumpToStep(idx: number) {
  stopPlay()
  replayStep.value = Math.max(0, Math.min(idx, totalSteps.value - 1))
  syncToStore()
}

// How many times this line has been reached so far, in this run
const lineOccurrence = computed(() => {
  const cur = currentStep.value
  if (!cur) return null
  const key = `${cur.line}\u0000${cur.code}`
  let total = 0
  let seen = 0
  for (let i = 0; i < steps.value.length; i++) {
    const s = steps.value[i]
    if (`${s.line}\u0000${s.code}` !== key) continue
    total++
    if (i <= replayStep.value) seen++
  }
  return total > 1 ? { seen, total } : null
})

// ─── Playback controls ────────────────────────────────────────────
function advance(step: () => number) {
  isInternal.value = true
  store.currentStep = step()
  store.highlightedLine = currentStep.value?.line || 0
  nextTick(() => { isInternal.value = false })
}

function startPlay() {
  stopPlay()
  isPlaying.value = true
  timer = setInterval(() => {
    if (keyOnly.value && keyPositions.value.length) {
      // Key-only mode: walk the key positions, wrapping around.
      const list = keyPositions.value
      const next = list.find(p => p > replayStep.value) ?? list[0]
      replayStep.value = next
    } else if (replayStep.value >= totalSteps.value - 1) {
      replayStep.value = 0  // loop
    } else {
      replayStep.value++
    }
    advance(() => replayStep.value)
  }, playSpeed.value)
}

function stopPlay() {
  isPlaying.value = false
  if (timer) { clearInterval(timer); timer = null }
}

function togglePlay() {
  if (isPlaying.value) stopPlay()
  else startPlay()
}

function toggleKeyOnly() {
  keyOnly.value = !keyOnly.value
  stopPlay()
  // Snap to the nearest key position so the next step is a meaningful one.
  if (keyOnly.value && !keyPositionSet.value.has(replayStep.value)) {
    const next = keyPositions.value.find(p => p >= replayStep.value)
    if (next != null) jumpToStep(next)
  }
}

function stepForward() {
  stopPlay()
  if (keyOnly.value) {
    const next = nextKeyPosition(1)
    if (next != null) jumpToStep(next)
    return
  }
  if (replayStep.value < totalSteps.value - 1) replayStep.value++
  syncToStore()
}

function stepBackward() {
  stopPlay()
  if (keyOnly.value) {
    const prev = nextKeyPosition(-1)
    if (prev != null) jumpToStep(prev)
    return
  }
  if (replayStep.value > 0) replayStep.value--
  syncToStore()
}

function goToStart() { stopPlay(); replayStep.value = 0; syncToStore() }
function goToEnd() { stopPlay(); replayStep.value = totalSteps.value - 1; syncToStore() }

function onSliderInput(e: Event) {
  stopPlay()
  replayStep.value = Number((e.target as HTMLInputElement).value)
  syncToStore()
}

function syncToStore() {
  isInternal.value = true
  store.currentStep = replayStep.value
  store.highlightedLine = currentStep.value?.line || 0
  nextTick(() => { isInternal.value = false })
}

// Speed control — three plain choices; a viewer does not need 0.25x gradations
const speedOptions = [
  { label: '慢', value: 1200 },
  { label: '正常', value: 600 },
  { label: '快', value: 300 },
]

function setSpeed(ms: number) {
  playSpeed.value = ms
  if (isPlaying.value) startPlay()  // restart with new speed
}

// Keyboard shortcuts
function onKeydown(e: KeyboardEvent) {
  if (store.activeTab !== 'replay') return
  if (e.key === ' ') { e.preventDefault(); togglePlay() }
  if (e.key === 'ArrowRight') { e.preventDefault(); stepForward() }
  if (e.key === 'ArrowLeft') { e.preventDefault(); stepBackward() }
  if (e.key === 'Home') { e.preventDefault(); goToStart() }
  if (e.key === 'End') { e.preventDefault(); goToEnd() }
}

// Auto-start when the replay tab opens with fresh data — the story should
// start playing on its own, not sit behind a paused play button. Each new
// analysis (or different code) gets exactly one automatic run.
let autoPlayedFor = ''
watch([totalSteps, () => store.activeTab], ([n, tab]) => {
  if (n > 0 && tab === 'replay') {
    const identity = `${store.analysisCode}\u0000${store.analysisFuncName}\u0000${n}`
    if (autoPlayedFor !== identity) {
      autoPlayedFor = identity
      replayStep.value = 0
      // A thousand-step trace is unwatchable raw — start on key steps.
      keyOnly.value = n > AUTO_KEY_ONLY_THRESHOLD
      startPlay()
    }
  }
}, { immediate: true })

// Keep the executed line in view while the movie runs
const codeViewEl = ref<HTMLElement | null>(null)
watch(replayStep, async () => {
  await nextTick()
  const view = codeViewEl.value
  if (!view) return
  const el = view.querySelector('.code-line.active') as HTMLElement | null
  if (!el) return
  const top = el.offsetTop
  if (top < view.scrollTop + 24 || top > view.scrollTop + view.clientHeight - 48) {
    view.scrollTo({ top: Math.max(0, top - view.clientHeight / 3), behavior: 'smooth' })
  }
})

// Sync from store
watch(() => store.currentStep, (s) => {
  if (isInternal.value) return
  if (store.activeTab === 'replay' && s < totalSteps.value && s !== replayStep.value) {
    replayStep.value = s
  }
})

onUnmounted(() => stopPlay())

// ─── Failure Attribution ──────────────────────────────────────────
const attribution = computed(() => store.failureAttribution)
const findings = computed(() => attribution.value?.findings || [])
const severity = computed(() => attribution.value?.severity || 'healthy')

const SEVERITY_COLORS: Record<string, string> = {
  healthy: '#10b981', warning: '#f59e0b', error: '#ef4444', critical: '#dc2626',
}
const SEVERITY_LABELS: Record<string, string> = {
  healthy: '健康', warning: '警告', error: '错误', critical: '严重',
}

const FINDING_ICONS: Record<string, string> = {
  infinite_loop: '∞', recursion_no_base: '↩', deep_recursion: '↕',
  stale_mutation: '♻', type_instability: '~', performance: '⚡',
  exception: '✖',
}

function findingStepsInRange(finding: any): boolean {
  if (!finding.steps?.length) return false
  return finding.steps.includes(replayStep.value)
}

// ─── Causal Chain ────────────────────────────────────────────────
const causal = computed(() => store.causalChain)
const causalChainLinks = computed<any[]>(() => causal.value?.causal_chain || [])
const causalSentences = computed(() => causal.value?.causal_sentences || [])
const divergencePoint = computed(() => causal.value?.divergence_point)

// Link rows only earn their space when something actually went wrong —
// for a healthy run the plain sentences below tell the same story with
// far less repetition.
const showChainLinks = computed(() =>
  causalChainLinks.value.some(l => l.role === 'root_cause' || l.role === 'failure_point')
)

// Re-run the light-up each time a new chain arrives
const chainRevealed = ref(false)
watch(() => causalChainLinks.value.map((l: any) => `${l.var}@${l.step}:${l.role}`).join('|'), async () => {
  if (!causalChainLinks.value.length) {
    chainRevealed.value = false
    return
  }
  chainRevealed.value = false
  await nextTick()
  requestAnimationFrame(() => { chainRevealed.value = true })
}, { immediate: true })

// ─── 调用瀑布 (call waterfall) ────────────────────────────────────
// 教科书讲递归的画法：每次调用占一行，一层层缩进下去；播放到哪，
// 哪一行点亮；调用返回时，回传值出现在条末端。Calls alive across the
// replay form the "层层调用、层层返回" picture.
interface CallSpan {
  callId: number
  depth: number
  label: string
  startStep: number
  endStep: number
  returnStep: number | null
  returnValue: string | null
}

const callSpans = computed<CallSpan[]>(() => {
  const events = store.callGraph || []
  if (!events.length || !totalSteps.value) return []
  // A call's step span = first to last recorded step of its frame
  const spans = new Map<number, { start: number; end: number }>()
  for (const s of steps.value) {
    const cid = Number(s.call_id || 0)
    if (!cid) continue
    const sp = spans.get(cid)
    if (sp) {
      sp.start = Math.min(sp.start, s.index)
      sp.end = Math.max(sp.end, s.index)
    } else {
      spans.set(cid, { start: s.index, end: s.index })
    }
  }
  return events
    .map((e: any): CallSpan => {
      const sp = spans.get(Number(e.call_id))
      const argValues = Object.values(e.args || {}).map(v => String(v))
      return {
        callId: Number(e.call_id),
        depth: Number(e.depth || 0),
        label: `${e.function}(${argValues.join(', ')})`,
        startStep: sp?.start ?? 0,
        endStep: sp?.end ?? e.return_step ?? totalSteps.value - 1,
        returnStep: e.return_step ?? null,
        returnValue: e.return_value ?? null,
      }
    })
    .sort((a, b) => a.startStep - b.startStep || a.depth - b.depth)
})

// A single top-level call adds no insight — the waterfall only appears
// when something actually nests (recursion, helper calls).
const showWaterfall = computed(() => callSpans.value.length > 1)

const callPlayheadStyle = computed(() => ({
  left: `calc(132px + (100% - 132px) * ${(replayStep.value / Math.max(1, totalSteps.value - 1)).toFixed(4)})`,
}))

function isCallStarted(c: CallSpan): boolean {
  return replayStep.value >= c.startStep
}
function isCallActive(c: CallSpan): boolean {
  return replayStep.value >= c.startStep && replayStep.value <= c.endStep
}
function isCallReturned(c: CallSpan): boolean {
  return c.returnStep != null && replayStep.value >= c.returnStep
}
function callBarStyle(c: CallSpan) {
  const total = Math.max(1, totalSteps.value)
  const hue = 205 + c.depth * 26
  return {
    left: `${(c.startStep / total) * 100}%`,
    width: `${Math.max(1.5, ((c.endStep - c.startStep + 1) / total) * 100)}%`,
    background: `hsl(${hue}, 80%, ${93 - Math.min(12, c.depth * 2.5)}%)`,
    borderColor: `hsl(${hue}, 55%, 58%)`,
  }
}
function shortCallValue(v: unknown, max = 14): string {
  const t = String(v ?? '')
  return t.length > max ? t.slice(0, max) + '…' : t
}

// ─── 对象和指针 (object graph from the same run) ──────────────────
const structureSteps = computed(() => store.structure || [])
</script>

<template>
  <div class="replay-panel">
    <!-- Empty state -->
    <div v-if="totalSteps === 0" class="replay-empty">
      <div class="empty-icon">▶</div>
      <p>还没有可以回放的运行记录</p>
    </div>

    <template v-else>
      <!-- Playback controls -->
      <div class="playback-bar">
        <div class="transport-controls">
          <button class="transport-btn" @click="goToStart" title="回到开头（Home）">⏮</button>
          <button class="transport-btn" @click="stepBackward" title="上一步（←）">⏪</button>
          <button class="transport-btn play-btn" :class="{ playing: isPlaying }" @click="togglePlay" title="播放/暂停（空格）">
            {{ isPlaying ? '⏸' : '▶' }}
          </button>
          <button class="transport-btn" @click="stepForward" title="下一步（→）">⏩</button>
          <button class="transport-btn" @click="goToEnd" title="跳到结尾（End）">⏭</button>
        </div>

        <!-- Timeline scrubber -->
        <div class="scrubber-row" :class="{ playing: isPlaying }">
          <span class="step-counter" :title="keyOnly ? '只跳关键步' : undefined">
            {{ replayStep + 1 }} / {{ totalSteps }}
            <em v-if="keyOnly" class="key-step-tag">关键步</em>
          </span>
          <input
            type="range"
            :min="0"
            :max="Math.max(0, totalSteps - 1)"
            :value="replayStep"
            @input="onSliderInput"
            class="scrubber"
          />
          <!-- Line markers on scrubber -->
          <div class="scrubber-markers">
            <div
              v-for="(s, i) in steps"
              :key="i"
              class="marker"
              :class="{
                changed: (s.changed || []).length > 0 || (s.new_vars || []).length > 0,
                key: keyOnly && keyPositionSet.has(Number(i)),
                current: i === replayStep,
              }"
              :style="{ left: `${(Number(i) / Math.max(1, totalSteps - 1)) * 100}%` }"
            />
          </div>
        </div>

        <!-- Key-step toggle (only for traces long enough to bore) -->
        <button
          v-if="showKeyToggle"
          class="key-toggle"
          :class="{ active: keyOnly }"
          :title="keyOnly ? '显示全部步骤' : '只保留关键步：每行第一次、调用/返回、条件翻转、套路关键步'"
          @click="toggleKeyOnly"
        >
          只跳关键步
        </button>

        <!-- Speed control -->
        <div class="speed-control">
          <button
            v-for="opt in speedOptions"
            :key="opt.value"
            :class="['speed-btn', { active: playSpeed === opt.value }]"
            @click="setSpeed(opt.value)"
          >
            {{ opt.label }}
          </button>
        </div>
      </div>

      <!-- 代码套路：这次运行里检测到的模式，点一下跳到它开始的地方 -->
      <div v-if="patterns.length" class="pattern-bar">
        <span class="pattern-title">这段代码的套路</span>
        <button
          v-for="p in patterns"
          :key="p.pattern_name"
          class="pattern-chip"
          :class="{ active: replayStep >= p.start_step && replayStep <= p.end_step }"
          :title="`第 ${p.start_step}–${p.end_step} 步：${p.description}`"
          @click="jumpToStep(p.start_step)"
        >
          {{ p.display_name }}
        </button>
      </div>

      <!-- 调用瀑布：一层层调下去，结果一层层传回来 -->
      <div v-if="showWaterfall" class="call-waterfall">
        <div class="waterfall-header">
          <span class="waterfall-title">调用瀑布</span>
          <span class="waterfall-sub">一层层调下去，结果一层层传回来</span>
        </div>
        <div class="waterfall-rows">
          <div class="waterfall-playhead" :style="callPlayheadStyle" />
          <div
            v-for="c in callSpans"
            :key="c.callId"
            class="waterfall-row"
            :class="{ pending: !isCallStarted(c), active: isCallActive(c) }"
          >
            <span class="waterfall-label">{{ c.label }}</span>
            <div class="waterfall-track">
              <div class="waterfall-bar" :style="callBarStyle(c)">
                <span
                  v-if="isCallReturned(c)"
                  class="waterfall-return"
                  :class="{ just: c.returnStep === replayStep }"
                >→ {{ shortCallValue(c.returnValue) }}</span>
              </div>
            </div>
          </div>
        </div>
      </div>

      <!-- 对象和指针：链表/树节点在内存里谁连着谁 -->
      <StructurePanel
        v-if="structureSteps.length"
        :structure="structureSteps"
        :step="replayStep"
      />

      <!-- Main content: 3-column layout -->
      <div class="replay-content">
        <!-- Column 1: Code with line highlighting -->
        <div class="code-column">
          <div class="column-header">
            <span class="column-title">代码走到哪</span>
            <span v-if="lineJumps.isJump" class="jump-badge">
              跳转：第 {{ lineJumps.from }} 行 → 第 {{ lineJumps.to }} 行
            </span>
          </div>
          <div class="code-view" ref="codeViewEl">
            <div
              v-for="(line, i) in (store.code || '').split('\n')"
              :key="i"
              :class="['code-line', {
                active: currentStep?.line === i + 1,
                prev: prevStep?.line === i + 1 && currentStep?.line !== i + 1,
                jumpTarget: lineJumps.isJump && lineJumps.to === i + 1,
                jumpSource: lineJumps.isJump && lineJumps.from === i + 1,
                causalRoot: causalChainLinks.some(l => l.line === i + 1 && (l.role === 'root_cause' || l.role === 'origin')),
                causalContrib: causalChainLinks.some(l => l.line === i + 1 && l.role === 'contributor'),
                causalResult: causalChainLinks.some(l => l.line === i + 1 && (l.role === 'result' || l.role === 'failure_point')),
              }]"
            >
              <span class="line-num">{{ i + 1 }}</span>
              <span class="line-code">{{ line }}</span>
            </div>
          </div>
        </div>

        <!-- Column 2: Variable state diff -->
        <div class="vars-column">
          <div class="column-header">
            <span class="column-title">什么东西变了</span>
            <span class="change-count">
              {{ varChanges.filter(v => v.type !== 'unchanged').length }} 个有变化
            </span>
          </div>
          <div class="vars-list">
            <div
              v-for="v in varChanges"
              :key="v.name"
              :class="['var-row', `type-${v.type}`, { flash: v.flash }]"
            >
              <div class="var-header">
                <span class="var-name">{{ v.name }}</span>
                <span :class="['var-badge', v.type]">
                  {{ v.type === 'new' ? '新出现' : v.type === 'changed' ? '变化了' : v.type === 'removed' ? '消失了' : '没变' }}
                </span>
                <span class="var-type">{{ typeName(v.currType || v.prevType) }}</span>
              </div>
              <div class="var-values">
                <div v-if="v.type === 'changed' || v.type === 'removed'" class="val-prev">
                  <span class="val-label">原来：</span>
                  <span class="val-text">{{ v.prevValue?.slice(0, 40) || '—' }}</span>
                </div>
                <div v-if="v.type !== 'removed'" class="val-curr">
                  <span class="val-label">{{ v.type === 'changed' ? '变成：' : '值是：' }}</span>
                  <span class="val-text">{{ v.currValue?.slice(0, 40) || '—' }}</span>
                </div>
              </div>
            </div>
          </div>
        </div>

        <!-- Column 3: Event narration + execution context -->
        <div class="context-column">
          <div class="column-header">
            <span class="column-title">这一步在干嘛</span>
          </div>

          <!-- Event type badge -->
          <div v-if="eventNarration" class="event-section">
            <div class="event-type-row">
              <span class="event-type-badge">
                {{ EVENT_LABELS[eventNarration.type] || eventNarration.type }}
              </span>
              <!-- How many times this line has run in this trace, in play order -->
              <span v-if="lineOccurrence" class="occurrence-badge" title="这一行在这次运行里一共执行了几次，现在是第几次">
                第 {{ lineOccurrence.seen }} / {{ lineOccurrence.total }} 次走过这一行
              </span>
            </div>

            <!-- Long trace: say where this step sits in the unfolded run -->
            <div v-if="keyOnly && totalSteps > KEY_ONLY_HINT_THRESHOLD" class="key-context">
              长轨迹只跳着看关键步（共 {{ totalSteps }} 步，关键步 {{ keyPositions.length }} 个）——关闭「只跳关键步」可逐步看全部
            </div>

            <!-- Narration -->
            <div v-if="eventNarration.narration" class="narration-text">
              {{ eventNarration.narration }}
            </div>

          </div>

        </div>
      </div>

      <!-- Causal Chain Visualization -->
      <div v-if="causalChainLinks.length > 0" class="causal-bar">
        <div class="causal-header">
          <span class="causal-title">结果是怎么来的</span>
          
        </div>

        <!-- Chain links: light up from RESULT back to ORIGIN on arrival -->
        <div class="causal-chain" :class="{ revealed: chainRevealed }" v-if="showChainLinks">
          <div
            v-for="(link, i) in causalChainLinks"
            :key="i"
            :class="['causal-link', `role-${link.role}`]"
            :style="{ '--reveal-delay': `${Math.max(0, causalChainLinks.length - 1 - i) * 90}ms` }"
            @click="replayStep = link.step"
          >
            <span class="link-role">{{ link.role === 'root_cause' ? '根因' : link.role === 'failure_point' ? '出问题' : link.role === 'origin' ? '起点' : link.role === 'result' ? '结果' : '经过' }}</span>
            <span class="link-var">{{ link.var }}</span>
            <span class="link-eq">=</span>
            <span class="link-value">{{ link.value?.slice(0, 20) }}</span>
            <span class="link-step">第 {{ link.step }} 步</span>
            <span class="link-line">第 {{ link.line }} 行</span>
          </div>
        </div>

        <!-- Causal sentences -->
        <div v-if="causalSentences.length" class="causal-sentences">
          <div v-for="(s, i) in causalSentences" :key="i" class="causal-sentence">
            {{ s }}
          </div>
        </div>

        <!-- Divergence point -->
        <div v-if="divergencePoint" class="divergence-point">
          <span class="divergence-icon">⚠</span>
          <span class="divergence-text">
            从这里开始跑偏（第 {{ divergencePoint.step }} 步）：{{ divergencePoint.var }} = {{ divergencePoint.value }}
          </span>
        </div>
      </div>

      <!-- Failure Attribution Diagnostics -->
      <div v-if="attribution && findings.length > 0" class="diagnostics-bar">
        <div class="diag-header">
          <span class="diag-icon" :style="{ color: SEVERITY_COLORS[severity] }">
            {{ severity === 'critical' ? '🚨' : severity === 'error' ? '⚠️' : '💡' }}
          </span>
          <span class="diag-title">运行诊断</span>
          <span class="diag-severity" :style="{ color: SEVERITY_COLORS[severity] }">
            {{ SEVERITY_LABELS[severity] }}
          </span>
          <span class="diag-summary">{{ attribution.summary }}</span>
        </div>

        <div class="findings-list">
          <div
            v-for="(finding, i) in findings"
            :key="i"
            :class="['finding-card', `sev-${finding.severity}`, { active: findingStepsInRange(finding) }]"
            @click="finding.steps?.length && (replayStep = finding.steps[0])"
          >
            <div class="finding-header">
              <span class="finding-icon">{{ FINDING_ICONS[finding.type] || '?' }}</span>
              <span class="finding-title">{{ finding.title }}</span>
              <span class="finding-severity" :style="{ color: SEVERITY_COLORS[finding.severity] }">
                {{ SEVERITY_LABELS[finding.severity] }}
              </span>
            </div>
            <div class="finding-desc">{{ finding.description }}</div>
            <div v-if="finding.suggestion" class="finding-suggestion">
              💡 {{ finding.suggestion }}
            </div>
            <div v-if="finding.steps?.length" class="finding-steps">
              涉及第 {{ finding.steps.slice(0, 5).join('、') }} 步{{ finding.steps.length > 5 ? ' 等' : '' }}
            </div>
          </div>
        </div>
      </div>
    </template>
  </div>
</template>


<style scoped>
.replay-panel {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-height: 100%;
}

.replay-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 12px;
  padding: 48px;
  color: var(--text-muted);
}

.empty-icon {
  font-size: 32px;
  opacity: 0.4;
}

/* ─── Pattern chips (detected code patterns) ─────────── */
.pattern-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  padding: 5px 10px;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--bg-card);
}

.pattern-title {
  font-size: 13px;
  color: var(--text-muted);
  margin-right: 2px;
}

.pattern-chip {
  font-size: 12px;
  font-weight: 500;
  padding: 2px 10px;
  border-radius: 999px;
  border: 1px solid var(--border);
  background: var(--bg-card);
  color: var(--text-dim);
  cursor: pointer;
  transition: background 0.15s, border-color 0.15s, color 0.15s;
}

.pattern-chip:hover {
  border-color: var(--border-strong);
  color: var(--text);
}

.pattern-chip.active {
  background: var(--primary);
  border-color: var(--primary);
  color: #ffffff;
}

/* ─── Call waterfall (recursion picture) ─────────────── */
.call-waterfall {
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--bg-card);
  padding: 10px 12px;
}

.waterfall-header {
  display: flex;
  align-items: baseline;
  gap: 8px;
  margin-bottom: 8px;
}

.waterfall-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--text);
}

.waterfall-sub {
  color: var(--text-muted);
  font-size: 12px;
}

.waterfall-rows {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.waterfall-playhead {
  position: absolute;
  top: -3px;
  bottom: -3px;
  width: 2px;
  background: var(--text-muted);
  opacity: 0.5;
  pointer-events: none;
  z-index: 2;
}

.waterfall-row {
  display: grid;
  grid-template-columns: 120px 1fr;
  gap: 10px;
  align-items: center;
  transition: opacity 0.25s;
}

.waterfall-row.pending {
  opacity: 0.25;
}

.waterfall-label {
  font-family: monospace;
  font-size: 12px;
  color: var(--text-muted);
  text-align: right;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.waterfall-row.active .waterfall-label {
  color: var(--text);
  font-weight: 700;
}

.waterfall-track {
  position: relative;
  height: 22px;
  background: var(--bg);
  border-radius: 4px;
}

.waterfall-bar {
  position: absolute;
  top: 2px;
  bottom: 2px;
  border-radius: 4px;
  border: 1px solid;
  display: flex;
  align-items: center;
  padding: 0 6px;
  overflow: hidden;
  transition: left 0.2s, width 0.2s;
}

.waterfall-return {
  font-size: 12px;
  font-weight: 600;
  font-family: monospace;
  color: var(--text);
  white-space: nowrap;
  border-radius: 3px;
  padding: 0 3px;
}

.waterfall-return.just {
  background: var(--primary);
  color: #ffffff;
}

/* ─── Playback bar ────────────────────────────────────── */
.playback-bar {
  display: flex;
  align-items: center;
  gap: 14px;
  padding: 8px 12px;
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: 6px;
}

.transport-controls {
  display: flex;
  gap: 4px;
  flex-shrink: 0;
}

.transport-btn {
  width: 30px;
  height: 30px;
  display: flex;
  align-items: center;
  justify-content: center;
  background: none;
  border: 1px solid var(--border);
  border-radius: 4px;
  cursor: pointer;
  font-size: 12px;
  color: var(--text-dim);
  transition: background 0.15s, border-color 0.15s;
}

.transport-btn:hover {
  background: var(--bg-card-hover);
  border-color: var(--border-strong);
}

.transport-btn.play-btn {
  width: 38px;
  font-size: 14px;
  background: var(--primary);
  color: #ffffff;
  border-color: var(--primary);
}

.transport-btn.play-btn:hover {
  background: var(--primary-hover);
}

.scrubber-row {
  flex: 1;
  display: flex;
  align-items: center;
  gap: 8px;
  position: relative;
}

.step-counter {
  font-size: 13px;
  color: var(--text-dim);
  min-width: 60px;
  text-align: center;
  font-family: monospace;
}

.scrubber {
  flex: 1;
  height: 4px;
  -webkit-appearance: none;
  appearance: none;
  background: var(--border);
  border-radius: 2px;
  outline: none;
  cursor: pointer;
}

.scrubber::-webkit-slider-thumb {
  -webkit-appearance: none;
  width: 12px;
  height: 12px;
  border-radius: 50%;
  background: var(--primary);
  cursor: pointer;
}

.scrubber-markers {
  position: absolute;
  top: 50%;
  left: 68px;
  right: 0;
  height: 6px;
  pointer-events: none;
}

.marker {
  position: absolute;
  width: 2px;
  height: 4px;
  background: var(--border);
  transform: translate(-50%, -50%);
}

.marker.changed {
  background: #9ca3af;
  height: 5px;
}

.marker.current {
  background: var(--primary);
  width: 3px;
  height: 12px;
}

.key-step-tag {
  display: inline-block;
  margin-left: 4px;
  padding: 0 4px;
  font-size: 11px;
  font-style: normal;
  font-weight: 600;
  color: var(--text-dim);
  background: var(--bg);
  border-radius: 3px;
  vertical-align: middle;
}

.key-toggle {
  flex-shrink: 0;
  padding: 3px 8px;
  font-size: 12px;
  background: none;
  border: 1px solid var(--border);
  border-radius: 4px;
  color: var(--text-muted);
  cursor: pointer;
  transition: border-color 0.15s, color 0.15s;
}

.key-toggle:hover {
  color: var(--text);
  border-color: var(--border-strong);
}

.key-toggle.active {
  background: var(--primary);
  border-color: var(--primary);
  color: #ffffff;
}

.marker.key {
  background: var(--text-muted);
  height: 7px;
  width: 2px;
}

.occurrence-badge {
  font-size: 12px;
  color: var(--text-muted);
  white-space: nowrap;
}

.key-context {
  font-size: 12px;
  color: var(--text-muted);
  background: var(--bg);
  border-radius: 4px;
  padding: 4px 8px;
  line-height: 1.45;
}

.speed-control {
  display: flex;
  gap: 2px;
  flex-shrink: 0;
}

.speed-btn {
  padding: 2px 7px;
  font-size: 12px;
  background: none;
  border: 1px solid var(--border);
  border-radius: 4px;
  cursor: pointer;
  color: var(--text-muted);
  transition: background 0.15s, color 0.15s, border-color 0.15s;
}

.speed-btn:hover {
  color: var(--text);
  border-color: var(--border-strong);
}

.speed-btn.active {
  background: var(--primary);
  color: #ffffff;
  border-color: var(--primary);
}

/* ─── Main content: 3-column ──────────────────────────── */
.replay-content {
  display: grid;
  grid-template-columns: 1fr 1fr 1fr;
  gap: 10px;
  /* Keep the three columns usable when the waterfall / diagnostics stack up
     above and below: grow the panel (it scrolls) instead of collapsing the
     columns to a sliver. */
  flex: 1 0 auto;
  min-height: 360px;
  overflow: hidden;
}

.column-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 6px 10px;
  border-bottom: 1px solid var(--border);
}

.column-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--text);
}

.jump-badge {
  font-size: 12px;
  color: var(--text-muted);
}

/* ─── Code column ─────────────────────────────────────── */
.code-column {
  display: flex;
  flex-direction: column;
  border: 1px solid var(--border);
  border-radius: 6px;
  overflow: hidden;
  background: var(--bg-card);
}

.code-view {
  flex: 1;
  overflow-y: auto;
  padding: 8px 0;
  font-family: 'Cascadia Code', 'Fira Code', monospace;
  font-size: 13px;
  line-height: 1.6;
  position: relative; /* offsetParent for active-line auto-scroll */
}

.code-line {
  display: flex;
  padding: 0 8px;
  border-left: 3px solid transparent;
}

.code-line.active {
  background: var(--bg);
  border-left-color: var(--text);
}

.code-line.prev {
  background: var(--bg);
  border-left-color: var(--border);
}

.code-line.jumpTarget {
  background: #f6fbf7;
  border-left-color: var(--success);
}

.code-line.jumpSource {
  background: #fef2f2;
  border-left-color: var(--error);
}

.line-num {
  width: 28px;
  text-align: right;
  padding-right: 8px;
  color: var(--text-muted);
  user-select: none;
  flex-shrink: 0;
}

.line-code {
  flex: 1;
  white-space: pre;
}

/* ─── Variables column ────────────────────────────────── */
.vars-column {
  display: flex;
  flex-direction: column;
  border: 1px solid var(--border);
  border-radius: 6px;
  overflow: hidden;
  background: var(--bg-card);
}

.vars-list {
  flex: 1;
  overflow-y: auto;
}

.var-row {
  padding: 6px 10px;
  border-bottom: 1px solid var(--border);
  border-left: 3px solid transparent;
}

.var-row.type-new {
  border-left-color: var(--success);
}

.var-row.type-changed {
  border-left-color: var(--warning);
}

.var-row.type-removed {
  border-left-color: var(--error);
}

.var-row.type-unchanged {
  opacity: 0.6;
}

.var-row.flash {
  animation: varFlash 0.5s ease-out;
}

@keyframes varFlash {
  0% { background: var(--bg); }
  100% { background: transparent; }
}

.var-header {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 2px;
}

.var-name {
  font-size: 13px;
  font-weight: 700;
  color: var(--text);
  font-family: monospace;
}

.var-badge {
  font-size: 11px;
  font-weight: 600;
  color: var(--text-muted);
}

.var-badge.changed { color: var(--warning); }
.var-badge.new { color: var(--success); }
.var-badge.removed { color: var(--error); }

.var-type {
  font-size: 12px;
  color: var(--text-muted);
  margin-left: auto;
}

.var-values {
  display: flex;
  flex-direction: column;
  gap: 1px;
}

.val-prev, .val-curr {
  display: flex;
  gap: 4px;
  font-size: 13px;
}

.val-label {
  color: var(--text-muted);
  min-width: 30px;
}

.val-text {
  font-family: monospace;
  color: var(--text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.val-prev .val-text {
  color: var(--text-muted);
  text-decoration: line-through;
}

.val-curr .val-text {
  color: var(--text);
}

/* ─── Context column ──────────────────────────────────── */
.context-column {
  display: flex;
  flex-direction: column;
  border: 1px solid var(--border);
  border-radius: 6px;
  overflow-y: auto;
  gap: 8px;
  padding: 10px;
  background: var(--bg-card);
}

.event-section {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.event-type-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.event-type-badge {
  font-size: 12px;
  font-weight: 600;
  color: var(--text-dim);
  padding: 1px 8px;
  border-radius: 4px;
  border: 1px solid var(--border);
  background: var(--bg);
}

.narration-text {
  font-size: 14px;
  color: var(--text);
  line-height: 1.6;
}

/* ─── Diagnostics bar ─────────────────────────────────── */
.diagnostics-bar {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px;
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: 6px;
}

.diag-header {
  display: flex;
  align-items: center;
  gap: 8px;
}

.diag-icon {
  font-size: 14px;
}

.diag-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--text);
}

.diag-severity {
  font-size: 12px;
  font-weight: 600;
}

.diag-summary {
  font-size: 13px;
  color: var(--text-muted);
  margin-left: auto;
}

.findings-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.finding-card {
  padding: 8px 10px;
  background: var(--bg);
  border: 1px solid var(--border);
  border-left-width: 3px;
  border-radius: 5px;
  cursor: pointer;
  transition: border-color 0.15s;
}

.finding-card:hover {
  border-color: var(--border-strong);
}

.finding-card.active {
  border-color: var(--text);
}

.finding-card.sev-critical,
.finding-card.sev-error {
  border-left-color: var(--error);
}

.finding-card.sev-warning {
  border-left-color: var(--warning);
}

.finding-header {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 4px;
}

.finding-icon {
  font-size: 13px;
  color: var(--text-muted);
}

.finding-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--text);
}

.finding-severity {
  font-size: 12px;
  font-weight: 600;
  margin-left: auto;
}

.finding-desc {
  font-size: 13px;
  color: var(--text-dim);
  line-height: 1.5;
  margin-bottom: 4px;
}

.finding-suggestion {
  font-size: 13px;
  color: var(--text);
  line-height: 1.5;
  padding: 4px 8px;
  background: var(--bg-card);
  border-radius: 4px;
}

.finding-steps {
  font-size: 12px;
  color: var(--text-muted);
  font-family: monospace;
  margin-top: 4px;
}

/* ─── Code line causal highlights ─────────────────────── */
.code-line.causalRoot {
  border-left-color: var(--error);
}

.code-line.causalContrib {
  border-left-color: var(--warning);
}

.code-line.causalResult {
  border-left-color: var(--success);
}

/* ─── Causal chain bar ────────────────────────────────── */
.causal-bar {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px;
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: 6px;
}

.causal-header {
  display: flex;
  align-items: center;
  gap: 8px;
}

.causal-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--text);
}

.causal-chain {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.causal-link {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 4px 8px;
  font-size: 13px;
  font-family: monospace;
  cursor: pointer;
  border-radius: 4px;
  transition: background 0.15s;
  opacity: 0.25;
  background: var(--bg);
}

/* Light the chain up from the outcome back to its origin, one link at a
   time. Animation (not transition) so hover feedback keeps no delay. */
.causal-chain.revealed .causal-link {
  animation: chainLightUp 0.4s ease both;
  animation-delay: var(--reveal-delay, 0ms);
}

@keyframes chainLightUp {
  from { opacity: 0.25; transform: translateX(8px); }
  55% { opacity: 1; }
  to { opacity: 1; transform: none; }
}

.causal-link:hover {
  background: var(--bg-card-hover);
}

.causal-link.role-root_cause {
  border-left: 3px solid var(--error);
}

.causal-link.role-contributor {
  border-left: 3px solid var(--warning);
}

.causal-link.role-failure_point {
  border-left: 3px solid var(--error);
}

.causal-link.role-origin {
  border-left: 3px solid var(--text-muted);
}

.causal-link.role-result {
  border-left: 3px solid var(--success);
}

.link-role {
  font-size: 12px;
  font-weight: 600;
  min-width: 30px;
  color: var(--text-muted);
}

.role-root_cause .link-role,
.role-failure_point .link-role { color: var(--error); }
.role-origin .link-role { color: var(--text-dim); }
.role-result .link-role { color: var(--success); }

.link-var {
  color: var(--text);
  font-weight: 600;
}

.link-eq {
  color: var(--text-muted);
}

.link-value {
  color: var(--text-dim);
}

.link-step {
  color: var(--text-muted);
  margin-left: auto;
}

.link-line {
  color: var(--text-muted);
  min-width: 24px;
  text-align: right;
}

.causal-sentences {
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.causal-sentence {
  font-size: 13px;
  color: var(--text);
  line-height: 1.5;
}

.divergence-point {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 4px 8px;
  background: #fef2f2;
  border-radius: 4px;
}

.divergence-icon {
  color: var(--error);
}

.divergence-text {
  font-size: 13px;
  color: #991b1b;
  font-family: monospace;
}
</style>
