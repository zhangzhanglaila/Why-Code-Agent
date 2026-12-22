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

const inputVars = computed(() => {
  return model.variableRoles.value
    .filter(v => v.role.includes('输入') || v.changes === 0 || v.firstStep <= 1)
    .slice(0, 5)
})

const outputVars = computed(() => {
  return model.variableRoles.value
    .filter(v => v.role.includes('结果'))
    .slice(0, 4)
})

const processText = computed(() => {
  const phases = model.phases.value.map(p => p.title).join(' -> ')
  return phases || '顺序执行'
})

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
        <template v-if="executionError.message"> —— {{ executionError.message }}</template>。
        下面的过程只到出错前为止。
      </span>
      <button v-if="executionError.step != null" class="alert-link" @click="jumpToErrorStep">看这一步 →</button>
    </section>
    <section v-else-if="runLimit" class="run-alert warn">
      <strong>这次运行被叫停了</strong>
      <span>{{ runLimit.message }}</span>
      <button class="alert-link" @click="jumpToLimitEnd">看最后一步 →</button>
    </section>

    <section class="hero">
      <div class="hero-main">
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
            <span v-if="s.step != null" class="logic-go">看这一步 →</span>
          </li>
        </ol>
        <button class="primary-link" @click="jumpToReplay">看逐步回放</button>

        <div class="experiment">
          <button class="experiment-toggle" @click="showExperiment = !showExperiment">
            🔄 换个输入试试{{ showExperiment ? ' ▾' : ' ▸' }}
          </button>
          <div v-if="showExperiment" class="experiment-body">
            <p class="experiment-hint">改一改输入，看看结果和过程怎么跟着变——逻辑就藏在这种变化里。</p>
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
        </div>
      </div>
    </section>

    <section class="flow-board">
      <article class="flow-card input">
        <span>一开始有什么</span>
        <strong>{{ inputVars.map(v => v.name).join('、') || '函数自带的初始值' }}</strong>
        <p>这些是代码开工前就准备好的数。</p>
      </article>
      <article class="flow-card process">
        <span>分几步做</span>
        <strong>{{ processText }}</strong>
        <p>按真实运行的先后顺序归纳出来。</p>
      </article>
      <article class="flow-card output">
        <span>最后得到什么</span>
        <strong>{{ outputVars.map(v => v.name).join('、') || 'return 的结果' }}</strong>
        <code>{{ resultPreview }}</code>
      </article>
    </section>

    <section class="limits">
      <strong>有些情况看不全。</strong>
      <span>需要联网、读写文件、要人输入，或者跑非常久的代码，只能解释真实运行到的那部分。</span>
    </section>

    <section class="section">
      <div class="section-head">
        <h3>每个东西是干嘛的</h3>
        <p>代码里的每个名字都有自己的任务。</p>
      </div>
      <div class="var-list">
        <article
          v-for="variable in model.variableRoles.value.slice(0, 8)"
          :key="variable.name"
          class="var-item"
          :style="{ '--role': variable.color }"
        >
          <div class="var-title">
            <strong>{{ variable.name }}</strong>
            <span>{{ variable.role }}</span>
          </div>
          <div class="var-flow">
            <code>{{ variable.firstValue || '初始未记录' }}</code>
            <b>-></b>
            <code>{{ variable.lastValue || '最终未记录' }}</code>
          </div>
          <p>{{ variable.evidence.join('；') }}</p>
        </article>
      </div>
    </section>

    <section class="section line-section">
      <div class="section-head">
        <h3>逐行解释</h3>
        <p>绿色代表本次运行走到了；灰色代表这次输入没有执行到。</p>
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
          <em v-if="item.reads.length || item.writes.length">
            用到：{{ item.reads.join('、') || '无' }}；改变了：{{ item.writes.join('、') || '无' }}
          </em>
        </button>
      </div>
    </section>
  </div>
</template>

<style scoped>
.understanding-panel {
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-height: 100%;
  padding: 14px;
  background: #f8fafc;
  color: var(--text);
}

.hero {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 14px;
}

.hero-main,
.flow-card,
.limits,
.section {
  border: 1px solid #dbe3ef;
  border-radius: 8px;
  background: #ffffff;
}

.hero-main {
  padding: 18px;
}

.logic-list {
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 7px;
  margin: 14px 0 0;
  padding: 12px;
  border: 1px dashed #c7d2e5;
  border-radius: 8px;
  background: #f8fafc;
}

.logic-list li {
  display: flex;
  align-items: baseline;
  gap: 9px;
  font-size: 14px;
  color: #0f172a;
}

.logic-list li.clickable {
  cursor: pointer;
}

.logic-list li.clickable:hover {
  background: #eef2f7;
  border-radius: 5px;
}

.logic-no {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 20px;
  height: 20px;
  border-radius: 50%;
  background: var(--primary-soft);
  color: var(--primary);
  font-size: 12px;
  font-weight: 800;
  transform: translateY(3px);
}

.logic-text {
  flex: 1;
  min-width: 0;
}

.logic-go {
  flex: 0 0 auto;
  color: var(--primary);
  font-size: 12px;
  font-weight: 700;
  opacity: 0;
  transition: opacity 0.15s;
}

.logic-list li.clickable:hover .logic-go {
  opacity: 1;
}

.experiment {
  margin-top: 12px;
}

.experiment-toggle {
  border: none;
  background: none;
  color: var(--primary);
  font-size: 14px;
  font-weight: 700;
  cursor: pointer;
  padding: 0;
}

.experiment-body {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-top: 8px;
  padding: 12px;
  border: 1px dashed #c7d2e5;
  border-radius: 8px;
  background: #f8fafc;
}

.experiment-hint {
  color: #64748b;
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
  color: #334155;
  text-align: right;
}

.experiment-input {
  flex: 1;
  min-width: 0;
  padding: 6px 8px;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  font-family: monospace;
  font-size: 13px;
  background: #ffffff;
  color: #0f172a;
}

.experiment-input:focus {
  outline: none;
  border-color: var(--primary);
}

.experiment-run {
  align-self: flex-start;
}

.eyebrow {
  display: block;
  margin-bottom: 6px;
  color: #64748b;
  font-size: 12px;
  font-weight: 800;
}

h2, h3, p {
  margin: 0;
}

h2 {
  color: #0f172a;
  font-size: 28px;
}

.hero-main p {
  margin-top: 8px;
  color: #334155;
  font-size: 15px;
  line-height: 1.65;
}

.primary-link {
  margin-top: 14px;
  padding: 8px 12px;
  border: 1px solid #2563eb;
  border-radius: 6px;
  background: #2563eb;
  color: #ffffff;
  font-weight: 800;
  cursor: pointer;
}

.flow-card span {
  color: #64748b;
  font-size: 12px;
  font-weight: 800;
}

.flow-card p,
.limits span,
.section-head p,
.var-item p,
.line-row p,
.line-row em {
  color: #64748b;
  font-size: 13px;
  line-height: 1.5;
}

.run-alert {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 8px;
  padding: 12px 16px;
  border-radius: 8px;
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
  color: var(--primary);
  font-weight: 700;
  cursor: pointer;
  padding: 0;
}

.flow-board {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
}

.flow-card {
  display: flex;
  flex-direction: column;
  gap: 7px;
  min-height: 118px;
  padding: 12px;
  border-top: 4px solid #2563eb;
}

.flow-card.process {
  border-top-color: #0891b2;
}

.flow-card.output {
  border-top-color: #dc2626;
}

.flow-card strong {
  color: #0f172a;
  font-size: 16px;
  overflow-wrap: anywhere;
}

code {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12px;
  overflow-wrap: anywhere;
}

.flow-card code {
  color: #334155;
}

.limits {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 11px 12px;
  border-color: #fed7aa;
  background: #fff7ed;
}

.limits strong {
  flex: 0 0 auto;
  color: #9a3412;
}

.section-head {
  padding: 12px;
  border-bottom: 1px solid #e2e8f0;
}

h3 {
  color: #0f172a;
  font-size: 15px;
}

.var-list,
.var-item {
  display: flex;
  flex-direction: column;
  gap: 7px;
  padding: 10px;
  border: 1px solid #e2e8f0;
  border-left: 4px solid var(--role, #475569);
  border-radius: 7px;
  background: #ffffff;
}

.var-title {
  display: flex;
  align-items: center;
  gap: 8px;
}

.var-title strong {
  flex: 1;
  color: #0f172a;
}

.var-title span {
  flex: 0 0 auto;
  padding: 3px 7px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--role, #475569), white 86%);
  color: var(--role, #475569);
  font-size: 11px;
  font-weight: 800;
}

.var-flow {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr);
  gap: 7px;
  align-items: center;
}

.var-flow code {
  min-width: 0;
  padding: 6px;
  border-radius: 5px;
  background: #f8fafc;
  color: #334155;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.var-flow b {
  color: #94a3b8;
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
  grid-template-columns: 54px minmax(180px, 1.2fr) 72px minmax(120px, 0.8fr);
  gap: 8px 10px;
  align-items: start;
  padding: 9px 12px;
  border: 0;
  border-bottom: 1px solid #e2e8f0;
  background: #ffffff;
  text-align: left;
  cursor: pointer;
}

.line-row.executed {
  background: #f0fdf4;
}

.line-row.errored {
  background: #fef2f2;
}

.line-row.errored .line-state {
  background: #fecaca;
  color: #991b1b;
}

.line-row:hover {
  background: #eff6ff;
}

.line-no {
  color: #64748b;
  font-weight: 900;
}

.line-row code {
  color: #0f172a;
  white-space: pre-wrap;
}

.line-state {
  justify-self: start;
  padding: 2px 7px;
  border-radius: 999px;
  background: #e2e8f0;
  color: #475569;
  font-size: 11px;
  font-weight: 800;
}

.line-row.executed .line-state {
  background: #bbf7d0;
  color: #166534;
}

.line-row strong {
  color: #0f172a;
}

.line-row p,
.line-row em {
  grid-column: 2 / -1;
  font-style: normal;
}

@media (max-width: 1100px) {
  .hero,
  .flow-board,
  .main-grid,
  .line-row {
    grid-template-columns: 1fr;
  }

  .line-row p,
  .line-row em {
    grid-column: auto;
  }
}
</style>
