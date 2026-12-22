<script setup lang="ts">
import { computed, ref } from 'vue'
import { useAnalysisStore } from '../store/analysisStore'
import { useSemanticModel } from '../composables/useSemanticModel'

const emit = defineEmits<{ rerun: [] }>()
const store = useAnalysisStore()
const model = useSemanticModel()

const resultPreview = computed(() => {
  const raw = store.insightResult?.result
  // Backend wraps results as {value, type} — show the value, not the wrapper.
  const value = raw != null && typeof raw === 'object' && 'value' in raw ? raw.value : raw
  if (value == null) return '无返回值'
  const text = typeof value === 'string' ? value : JSON.stringify(value)
  return text.length > 120 ? `${text.slice(0, 120)}...` : text
})

// The function has required parameters we could not guess — ask the user
// for values instead of running it with None.
const needsInputs = computed(() =>
  store.insightResult?.error_type === 'NeedsInputError'
    ? (store.insightResult?.needed_inputs || store.insightResult?.inputs || [])
    : [],
)
const draftInputs = ref<Record<string, string>>({})

function parseInput(raw: string): unknown {
  const t = raw.trim()
  if (!t) return undefined
  try {
    return JSON.parse(t)
  } catch {
    return t
  }
}

function submitInputs() {
  const parsed: Record<string, unknown> = {}
  for (const item of needsInputs.value) {
    const val = parseInput(draftInputs.value[item.name] ?? '')
    if (val !== undefined) parsed[item.name] = val
  }
  store.argOverrides = parsed
  emit('rerun')
}
</script>

<template>
  <div class="insight-panel">
    <section v-if="!store.hasResults" class="welcome">
      <div v-if="needsInputs.length" class="welcome-main">
        <span class="eyebrow">需要你填几个输入</span>
        <h2>这段代码要你给它一些数据</h2>
        <p>系统猜不出下面这些参数是什么，请填上它们的值（用 Python / JSON 写法，如 5、[1, 2, 3]、"hello"），再运行一次。</p>
        <div class="needs-form">
          <div v-for="item in needsInputs" :key="item.name" class="needs-row">
            <span class="needs-name">{{ item.name }}</span>
            <input
              v-model="draftInputs[item.name]"
              class="needs-input"
              placeholder="例如 5、[1, 2, 3]、&quot;hello&quot;"
              @keydown.enter="submitInputs"
            />
          </div>
          <button class="btn btn-primary" :disabled="store.loading" @click="submitInputs">
            {{ store.loading ? '运行中...' : '用这些输入运行' }}
          </button>
        </div>
      </div>
      <div v-else class="welcome-main">
        <span class="eyebrow">Why-Code-Agent</span>
        <h2>看懂一段代码，不用会写代码</h2>
        <p>系统会真的把这段代码运行一遍，用大白话告诉你它做了什么、每一步发生了什么、结果是怎么来的。选右上角的示例或粘贴你的代码，点“分析代码”。</p>
      </div>

    </section>

    <section v-else class="result">
      <div class="summary">
        <span class="eyebrow">洞察摘要</span>
        <h2>{{ model.algorithmLabel.value }}</h2>
        <p>{{ model.summary.value }}</p>
      </div>

      <div class="result-value">
        <span>返回结果</span>
        <code>{{ resultPreview }}</code>
      </div>

      <div class="metric-grid">
        <div v-for="metric in model.metrics.value" :key="metric.label" class="metric">
          <strong>{{ metric.value }}</strong>
          <span>{{ metric.label }}</span>
        </div>
      </div>

      <div class="phase-list">
        <article v-for="phase in model.phases.value" :key="phase.id" class="phase" :style="{ '--phase': phase.color }">
          <strong>{{ phase.title }}</strong>
          <span>{{ phase.steps.length }} 步 · {{ phase.summary }}</span>
        </article>
      </div>
    </section>
  </div>
</template>

<style scoped>
.insight-panel {
  height: 100%;
  overflow-y: auto;
  padding: 16px;
  background: #f8fafc;
}

.welcome,
.result {
  display: flex;
  flex-direction: column;
  gap: 14px;
  max-width: 980px;
  margin: 0 auto;
}

.welcome-main,
.summary,
.result-value {
  border: 1px solid #dbe3ef;
  border-radius: 8px;
  background: #ffffff;
  padding: 18px;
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
  font-size: 24px;
}

.welcome-main p,
.summary p {
  margin-top: 8px;
  color: #64748b;
  font-size: 14px;
  line-height: 1.6;
}

.section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 10px;
}

h3 {
  color: #0f172a;
  font-size: 15px;
}

.phase-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.result-value {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.result-value span {
  color: #64748b;
  font-size: 12px;
  font-weight: 800;
}

code {
  color: #0f172a;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  overflow-wrap: anywhere;
}

.metric {
  display: flex;
  align-items: baseline;
  gap: 7px;
}

.metric strong {
  color: #0f172a;
  font-size: 20px;
}

.metric span {
  color: #64748b;
  font-size: 12px;
}

.phase {
  border-left: 4px solid var(--phase);
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.needs-form {
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin-top: 14px;
}

.needs-row {
  display: flex;
  align-items: center;
  gap: 10px;
}

.needs-name {
  min-width: 110px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-weight: 700;
  color: #0f172a;
}

.needs-input {
  flex: 1;
  min-width: 0;
  padding: 8px 10px;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  font-size: 14px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}

.needs-input:focus {
  outline: none;
  border-color: var(--primary);
}

</style>
