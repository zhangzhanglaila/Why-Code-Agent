<script setup lang="ts">
import { computed, ref } from 'vue'
import { useAnalysisStore } from '../store/analysisStore'
import { useSemanticModel } from '../composables/useSemanticModel'

const emit = defineEmits<{ rerun: [] }>()
const store = useAnalysisStore()
const model = useSemanticModel()

const showExperiment = ref(false)
const draftInputs = ref<Record<string, string>>({})

const inputs = computed(() => store.insightResult?.inputs || [])

function inputText(v: unknown): string {
  if (v == null) return ''
  if (typeof v === 'object') return JSON.stringify(v)
  return String(v)
}

function parseInput(raw: string): unknown {
  const t = raw.trim()
  if (!t) return undefined
  try {
    return JSON.parse(t)
  } catch {
    return t
  }
}

function rerunWithInputs() {
  const parsed: Record<string, unknown> = {}
  for (const [k, v] of Object.entries(draftInputs.value)) {
    const val = parseInput(v)
    if (val !== undefined) parsed[k] = val
  }
  store.argOverrides = parsed
  showExperiment.value = false
  emit('rerun')
}

const resultPreview = computed(() => {
  const raw = store.insightResult?.result
  if (raw == null) {
    if (store.insightResult?.execution_error) return '没有跑完，所以没有返回值'
    if (store.insightResult?.limit) return '被叫停了，没有返回值'
    return '无返回值'
  }
  // Backend wraps results as {value, type} — show the value, not the wrapper.
  const value = raw != null && typeof raw === 'object' && 'value' in raw ? raw.value : raw
  if (value == null) return '无返回值'
  const text = typeof value === 'string' ? value : JSON.stringify(value)
  return text.length > 180 ? `${text.slice(0, 180)}...` : text
})

const executionError = computed(() => store.insightResult?.execution_error || null)
const runLimit = computed(() => store.insightResult?.limit || null)
const errorLine = computed(() => executionError.value?.line || null)

function jumpToErrorStep() {
  const step = executionError.value?.step
  if (step != null) jumpToStep(step)
}

function jumpToLimitEnd() {
  jumpToStep(model.steps.value[model.steps.value.length - 1]?.index)
}

const lineExplanations = computed(() => {
  const byLine = new Map<number, typeof model.semanticSteps.value>()
  for (const step of model.semanticSteps.value) {
    if (!byLine.has(step.line)) byLine.set(step.line, [])
    byLine.get(step.line)!.push(step)
  }

  const source = store.analysisCode || store.code
  return source.split(/\r?\n/).map((raw, i) => {
    const line = i + 1
    const text = raw.trim()
    const steps = byLine.get(line) || []
    const writes = [...new Set(steps.flatMap(step => step.writes))]
    const reads = [...new Set(steps.flatMap(step => step.reads))]
    return {
      line,
      code: raw,
      trimmed: text,
      executed: steps.length > 0,
      count: steps.length,
      title: steps[0]?.title || (text ? '这次没跑到' : '空行'),
      explanation: steps[0]?.evidence || (text ? '这次的输入没有走到这行，可能是不满足条件，或者只是个定义。' : '空行不会被执行。'),
      reads,
      writes,
      firstStep: steps[0]?.index,
    }
  }).filter(item => item.trimmed)
})

const plainConclusion = computed(() => {
  return model.storyLine.value
})

function jumpToStep(index?: number) {
  if (index == null) return
  const rawIndex = model.steps.value.findIndex(step => step.index === index)
  if (rawIndex >= 0) store.currentStep = rawIndex
  const step = model.steps.value[rawIndex]
  store.highlightedLine = step?.line || 0
  store.activeTab = 'replay'
}

function jumpToReplay() {
  store.activeTab = 'replay'
}
</script>

<template>
  <div class="understanding-panel">
    <section v-if="executionError" class="run-alert error">
      <strong>第 {{ executionError.line || '?' }} 行出错了</strong>
      <span>
        代码跑到这里抛出了一个错误：{{ executionError.type }}
        <template v-if="executionError.message"> —— {{ executionError.message }}</template>
      </span>
      <button v-if="executionError.step != null" class="alert-link" @click="jumpToErrorStep">看这一步 →</button>
    </section>
    <section v-else-if="runLimit" class="run-alert warn">
      <strong>这次运行被叫停了</strong>
      <span>{{ runLimit.message }}</span>
      <button class="alert-link" @click="jumpToLimitEnd">看最后一步 →</button>
    </section>

    <section class="hero-main">
      <span class="eyebrow">一眼看懂</span>
      <h2>{{ model.algorithmLabel.value }}</h2>
      <p>{{ plainConclusion }}</p>
      <ol v-if="model.logicSteps.value.length" class="logic-list">
        <li
          v-for="(s, i) in model.logicSteps.value"
          :key="i"
          :class="{ clickable: s.step != null }"
          @click="s.step != null && jumpToStep(s.step)"
        >
          <span class="logic-no">{{ i + 1 }}</span>
          <span class="logic-text">{{ s.text }}</span>
        </li>
      </ol>

      <div class="hero-actions">
        <button class="btn btn-primary" @click="jumpToReplay">看逐步回放</button>
        <button class="experiment-toggle" @click="showExperiment = !showExperiment">
          {{ showExperiment ? '收起输入' : '换个输入试试' }}
        </button>
      </div>
      <div v-if="showExperiment" class="experiment-body">
        <p class="experiment-hint">改一改输入，看看结果和过程怎么跟着变。</p>
        <div v-for="item in inputs" :key="item.name" class="experiment-row">
          <span class="experiment-name">{{ item.name }}</span>
          <input
            v-model="draftInputs[item.name]"
            class="experiment-input"
            :placeholder="inputText(item.value)"
            @focus="draftInputs[item.name] = draftInputs[item.name] ?? inputText(item.value)"
          />
        </div>
        <button class="btn btn-primary experiment-run" :disabled="store.loading" @click="rerunWithInputs">
          {{ store.loading ? '运行中...' : '用新输入重新运行' }}
        </button>
      </div>

      <div class="result-line">
        <span>返回结果</span>
        <code>{{ resultPreview }}</code>
      </div>
    </section>

    <section class="section">
      <div class="section-head">
        <h3>每个东西是干嘛的</h3>
      </div>
      <div class="var-list">
        <article
          v-for="variable in model.variableRoles.value.slice(0, 8)"
          :key="variable.name"
          class="var-item"
        >
          <div class="var-title">
            <strong>{{ variable.name }}</strong>
            <span class="var-role">{{ variable.role }}</span>
          </div>
          <div class="var-flow">
            <code>{{ variable.firstValue || '初始未记录' }}</code>
            <b>→</b>
            <code>{{ variable.lastValue || '最终未记录' }}</code>
          </div>
        </article>
      </div>
    </section>

    <section class="section line-section">
      <div class="section-head">
        <h3>逐行解释</h3>
        <p>绿色是这次运行走过的行。</p>
      </div>
      <div class="line-list">
        <button
          v-for="item in lineExplanations"
          :key="item.line"
          class="line-row"
          :class="{ executed: item.executed, errored: item.line === errorLine }"
          @click="jumpToStep(item.firstStep)"
        >
          <span class="line-no">L{{ item.line }}</span>
          <code>{{ item.code }}</code>
          <span class="line-state">{{ item.line === errorLine ? '出错' : item.executed ? `${item.count} 次` : '未执行' }}</span>
          <strong>{{ item.title }}</strong>
          <p>{{ item.explanation }}</p>
        </button>
      </div>
    </section>
  </div>
</template>
<style scoped>
.understanding-panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-height: 100%;
  color: var(--text);
}

.hero-main,
.section {
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--bg-card);
}

.hero-main {
  padding: 16px 18px;
}

.eyebrow {
  display: block;
  margin-bottom: 4px;
  color: var(--text-muted);
  font-size: 12px;
  font-weight: 600;
}

h2, h3, p {
  margin: 0;
}

h2 {
  color: var(--text);
  font-size: 24px;
}

.hero-main > p {
  margin-top: 6px;
  color: var(--text-dim);
  font-size: 15px;
  line-height: 1.65;
}

.logic-list {
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin: 12px 0 0;
  padding: 10px 12px;
  border-radius: 6px;
  background: var(--bg);
}

.logic-list li {
  display: flex;
  align-items: baseline;
  gap: 9px;
  font-size: 14px;
  color: var(--text);
  padding: 2px 4px;
  border-radius: 4px;
}

.logic-list li.clickable {
  cursor: pointer;
}

.logic-list li.clickable:hover {
  background: var(--bg-card);
}

.logic-no {
  flex: 0 0 auto;
  width: 18px;
  color: var(--text-muted);
  font-size: 12px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
}

.logic-text {
  flex: 1;
  min-width: 0;
}

.hero-actions {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-top: 12px;
}

.hero-actions .btn {
  padding: 6px 14px;
  font-size: 14px;
}

.experiment-toggle {
  border: none;
  background: none;
  color: var(--text-muted);
  font-size: 13px;
  cursor: pointer;
  padding: 0;
}

.experiment-toggle:hover {
  color: var(--text);
}

.experiment-body {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-top: 10px;
  padding: 12px;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--bg);
}

.experiment-hint {
  color: var(--text-muted);
  font-size: 13px;
}

.experiment-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.experiment-name {
  flex: 0 0 90px;
  font-family: monospace;
  font-size: 13px;
  color: var(--text-dim);
  text-align: right;
}

.experiment-input {
  flex: 1;
  min-width: 0;
  padding: 6px 8px;
  border: 1px solid var(--border-strong);
  border-radius: 6px;
  font-family: monospace;
  font-size: 13px;
  background: var(--bg-card);
  color: var(--text);
}

.experiment-input:focus {
  outline: none;
  border-color: var(--accent);
}

.experiment-run {
  align-self: flex-start;
}

.result-line {
  display: flex;
  align-items: baseline;
  gap: 8px;
  margin-top: 12px;
  padding-top: 10px;
  border-top: 1px solid var(--border);
  font-size: 13px;
}

.result-line span {
  flex: 0 0 auto;
  color: var(--text-muted);
}

.result-line code {
  color: var(--text);
  font-size: 13px;
}

.run-alert {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 8px;
  padding: 10px 14px;
  border-radius: 6px;
  border: 1px solid #fca5a5;
  background: #fef2f2;
  color: #991b1b;
  font-size: 14px;
  line-height: 1.5;
}

.run-alert.warn {
  border-color: #fcd34d;
  background: #fffbeb;
  color: #92400e;
}

.run-alert span {
  flex: 1 1 320px;
  min-width: 0;
}

.alert-link {
  flex: 0 0 auto;
  border: none;
  background: none;
  color: inherit;
  font-weight: 700;
  cursor: pointer;
  padding: 0;
  text-decoration: underline;
}

.var-list,
.var-item {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 10px 12px;
}

.var-item {
  border-top: 1px solid var(--border);
}

.var-title {
  display: flex;
  align-items: center;
  gap: 8px;
}

.var-title strong {
  flex: 1;
  color: var(--text);
  font-family: monospace;
  font-size: 14px;
}

.var-role {
  flex: 0 0 auto;
  color: var(--text-muted);
  font-size: 12px;
}

.var-flow {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr);
  gap: 7px;
  align-items: center;
}

.var-flow code {
  min-width: 0;
  padding: 4px 6px;
  border-radius: 4px;
  background: var(--bg);
  color: var(--text-dim);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.var-flow b {
  color: var(--text-muted);
  font-weight: 400;
}

code {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12px;
  overflow-wrap: anywhere;
}

.section-head {
  padding: 12px 12px 8px;
  border-bottom: 1px solid var(--border);
}

.section-head p {
  margin-top: 2px;
  color: var(--text-muted);
  font-size: 13px;
}

h3 {
  color: var(--text);
  font-size: 14px;
  font-weight: 600;
}

.line-section {
  overflow: hidden;
}

.line-list {
  display: flex;
  flex-direction: column;
}

.line-row {
  display: grid;
  grid-template-columns: 44px minmax(160px, 1.2fr) 60px minmax(100px, 0.8fr);
  gap: 4px 10px;
  align-items: baseline;
  padding: 8px 12px;
  border: 0;
  border-bottom: 1px solid var(--border);
  background: var(--bg-card);
  text-align: left;
  cursor: pointer;
}

.line-row:last-child {
  border-bottom: 0;
}

.line-row.executed {
  background: #f6fbf7;
}

.line-row.errored {
  background: #fef2f2;
}

.line-row.errored .line-state {
  background: #fecaca;
  color: #991b1b;
}

.line-row:hover {
  background: var(--bg);
}

.line-no {
  color: var(--text-muted);
  font-size: 12px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.line-row code {
  color: var(--text);
  white-space: pre-wrap;
}

.line-state {
  justify-self: start;
  color: var(--text-muted);
  font-size: 12px;
}

.line-row.executed .line-state {
  color: var(--success);
}

.line-row strong {
  color: var(--text);
  font-size: 13px;
  font-weight: 600;
}

.line-row p {
  grid-column: 2 / -1;
  color: var(--text-muted);
  font-size: 13px;
  line-height: 1.5;
}

@media (max-width: 1100px) {
  .line-row {
    grid-template-columns: 1fr;
  }

  .line-row p {
    grid-column: auto;
  }
}
</style>
