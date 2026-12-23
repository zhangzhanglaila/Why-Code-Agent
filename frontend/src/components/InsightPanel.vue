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
        <h2>看懂一段代码，不用会写代码</h2>
        <p>系统会真的把这段代码运行一遍，用大白话告诉你它做了什么、每一步发生了什么、结果是怎么来的。选右上角的示例或粘贴你的代码，点“分析代码”。</p>
      </div>
    </section>

    <section v-else class="result">
      <div class="summary">
        <h2>{{ model.algorithmLabel.value }}</h2>
        <p>{{ model.summary.value }}</p>
      </div>

      <div class="result-value">
        <span>返回结果</span>
        <code>{{ resultPreview }}</code>
      </div>

      <div class="metric-grid">
        <div v-for="metric in model.metrics.value.slice(0, 4)" :key="metric.label" class="metric">
          <strong>{{ metric.value }}</strong>
          <span>{{ metric.label }}</span>
        </div>
      </div>
    </section>
  </div>
</template>

<style scoped>
.insight-panel {
  height: 100%;
  overflow-y: auto;
  max-width: 760px;
  margin: 0 auto;
  padding-top: 8px;
}

.welcome,
.result {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.welcome-main,
.summary,
.result-value {
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--bg-card);
  padding: 16px 18px;
}

h2, p {
  margin: 0;
}

h2 {
  color: var(--text);
  font-size: 22px;
}

.welcome-main p,
.summary p {
  margin-top: 8px;
  color: var(--text-dim);
  font-size: 14px;
  line-height: 1.6;
}

.result-value {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.result-value span {
  color: var(--text-muted);
  font-size: 12px;
  font-weight: 600;
}

code {
  color: var(--text);
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  overflow-wrap: anywhere;
}

.metric-grid {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 24px;
  padding: 2px 2px;
}

.metric {
  display: flex;
  align-items: baseline;
  gap: 6px;
}

.metric strong {
  color: var(--text);
  font-size: 18px;
}

.metric span {
  color: var(--text-muted);
  font-size: 12px;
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
  color: var(--text);
}

.needs-input {
  flex: 1;
  min-width: 0;
  padding: 8px 10px;
  border: 1px solid var(--border-strong);
  border-radius: 6px;
  font-size: 14px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}

.needs-input:focus {
  outline: none;
  border-color: var(--accent);
}
</style>
