<script setup lang="ts">
import { onMounted, onUnmounted, onErrorCaptured, ref } from 'vue'
import TopBar from './components/TopBar.vue'
import CodeEditor from './components/CodeEditor.vue'
import AnalysisPanel from './components/AnalysisPanel.vue'
import RuntimeReplayPanel from './components/RuntimeReplayPanel.vue'
import InsightPanel from './components/InsightPanel.vue'
import ErrorToast from './components/ErrorToast.vue'
import { useAnalysisStore } from './store/analysisStore'
import {
  getInsight,
  getCausalChain,
  getFailureAttribution,
} from './api/analysis'

const store = useAnalysisStore()
const componentError = ref('')

onErrorCaptured((err, instance, info) => {
  const stack = (err as Error)?.stack || String(err)
  const short = stack.split('\n').slice(0, 3).join(' | ')
  componentError.value = short
  console.error('[Vue Error Captured]', err, '\nComponent:', instance?.$options?.name || (instance as any)?.type?.name || 'unknown', '\nInfo:', info, '\nStack:', stack)
  return false
})

const DEMOS: Record<string, string> = {
  fibonacci: `def fibonacci(n=8):
    memo = {}
    a, b = 0, 1
    for i in range(n):
        memo[i] = a
        a, b = b, a + b
    return memo`,

  factorial: `def factorial(n=5):
    if n <= 1:
        return 1
    return n * factorial(n - 1)`,

  linked_list: `class Node:
    def __init__(self, val):
        self.val = val
        self.next = None

def build_and_traverse():
    n1 = Node(3)
    n2 = Node(7)
    n3 = Node(1)
    n1.next = n2
    n2.next = n3
    current = n1
    total = 0
    while current is not None:
        total += current.val
        current = current.next
    return total`,

  filter_sort: `def process_data():
    arr = [3, 1, 4, 1, 5, 9, 2, 6]
    result = []
    for item in arr:
        if item > 3:
            result.append(item)
    sorted_result = sorted(result)
    return sum(sorted_result)`,

  scores: `def analyze_scores(scores=[45, 82, 67, 93, 58]):
    passed = []
    total = 0
    for s in scores:
        if s >= 60:
            passed.append(s)
            total += s
    average = total / len(passed) if passed else 0
    return {"passed": passed, "average": average}`,
}

async function runAnalysis() {
  const requestCode = store.code
  const requestFuncName = store.funcName
  const requestLanguage = store.language
  const requestOverrides = { ...store.argOverrides }
  store.loading = true
  store.error = ''
  store.reset()
  try {
    const [insightRes, causalRes, failureRes] = await Promise.allSettled([
      getInsight(requestCode, requestFuncName, requestLanguage, requestOverrides),
      getCausalChain(requestCode, requestFuncName, requestLanguage),
      getFailureAttribution(requestCode, requestFuncName, requestLanguage),
    ])

    if (store.code !== requestCode || store.funcName !== requestFuncName || store.language !== requestLanguage) {
      store.error = '代码已改变，请重新分析。'
      return
    }

    if (insightRes.status === 'fulfilled') {
      store.insightResult = insightRes.value
      if (insightRes.value.success) {
        store.analysisCode = requestCode
        store.analysisFuncName = requestFuncName
        store.analysisLanguage = requestLanguage
      } else {
        store.error = insightRes.value.error || '分析失败'
      }
    } else {
      store.error = insightRes.reason?.message || '分析失败'
    }

    if (causalRes.status === 'fulfilled' && causalRes.value?.success) {
      store.causalChain = causalRes.value.causal_chain
      store.callGraph = causalRes.value.call_graph
    }
    if (failureRes.status === 'fulfilled' && failureRes.value?.success) {
      store.failureAttribution = failureRes.value.attribution
    }

    if (store.hasResults) {
      store.activeTab = 'analysis'
    }
  } catch (e: any) {
    store.error = e.message
  } finally {
    store.loading = false
  }
}

function loadDemo(name: string) {
  store.setCode(DEMOS[name] || '')
}

function onKeydown(e: KeyboardEvent) {
  if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
    e.preventDefault()
    if (!store.loading && store.code.trim()) runAnalysis()
  }
}

onMounted(() => {
  window.addEventListener('keydown', onKeydown)
  // First load: start the demo by itself. The fastest way to understand
  // what this tool does is to watch it run once — no clicking required.
  if (!store.hasResults && !store.loading) {
    runAnalysis()
  }
})
onUnmounted(() => window.removeEventListener('keydown', onKeydown))
</script>

<template>
  <TopBar @analyze="runAnalysis" @demo="loadDemo" />
  <ErrorToast />

  <div class="main-layout">
    <!-- The editor is hidden while replaying: the replay's own code column
         becomes the single place code is shown. -->
    <div class="left-panel" v-show="store.activeTab !== 'replay'">
      <CodeEditor />
    </div>

    <div class="right-panel">
      <div class="debug-bar" v-if="componentError">
        ERROR: {{ componentError }}
      </div>

      <div v-if="store.loading" class="loading-overlay">
        <div class="loading-spinner"></div>
        <div class="loading-text">正在分析代码...</div>
      </div>

      <div class="tab-bar" v-if="store.hasResults">
        <button
          v-for="tab in (['analysis', 'replay'] as const)"
          :key="tab"
          :class="['tab-btn', { active: store.activeTab === tab }]"
          @click="store.activeTab = tab"
        >
          {{ tab === 'analysis' ? '看懂这段代码' : '一步一步回放' }}
        </button>
      </div>

      <div class="panels">
        <InsightPanel v-if="!store.hasResults && !store.loading" />
        <AnalysisPanel v-if="store.activeTab === 'analysis' && store.hasResults" @rerun="runAnalysis" />
        <RuntimeReplayPanel v-if="store.activeTab === 'replay' && store.hasResults" />
      </div>
    </div>
  </div>
</template>

<style scoped>
.main-layout {
  display: flex;
  flex: 1;
  overflow: hidden;
  min-width: 0;
}

.left-panel {
  width: 42%;
  min-width: 420px;
  border-right: 1px solid var(--border);
  display: flex;
  flex-direction: column;
  background: var(--bg-card);
}

.right-panel {
  flex: 1;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  position: relative;
  min-width: 0;
}

.loading-overlay {
  position: absolute;
  inset: 0;
  background: rgba(240,242,245,0.92);
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  z-index: 10;
}

.loading-spinner {
  width: 40px;
  height: 40px;
  border: 3px solid var(--border);
  border-top-color: var(--primary);
  border-radius: 50%;
  animation: spin 0.8s linear infinite;
}

@keyframes spin { to { transform: rotate(360deg); } }

.loading-text {
  margin-top: 12px;
  color: var(--text-dim);
  font-size: 14px;
}

.tab-bar {
  display: flex;
  align-items: center;
  gap: 6px;
  border-bottom: 1px solid var(--border);
  padding: 8px 12px 0;
  flex-shrink: 0;
  background: var(--bg-card);
  overflow-x: auto;
  overflow-y: hidden;
}

.tab-btn {
  padding: 9px 14px;
  background: none;
  border: none;
  color: var(--text-muted);
  font-size: 14px;
  font-weight: 700;
  cursor: pointer;
  border-bottom: 2px solid transparent;
  border-radius: 6px 6px 0 0;
  transition: all 0.2s;
  white-space: nowrap;
}

.tab-btn:hover {
  color: var(--text);
  background: var(--bg-card-hover);
}

.tab-btn.active {
  color: var(--primary);
  background: var(--primary-soft);
  border-bottom-color: var(--primary);
}

.panels {
  flex: 1;
  overflow-y: auto;
  padding: 16px;
  min-height: 0;
}

.debug-bar {
  font-size: 14px;
  font-family: monospace;
  color: #92400e;
  background: #fffbeb;
  border-bottom: 1px solid #fbbf24;
  padding: 6px 12px;
  flex-shrink: 0;
}

@media (max-width: 1100px) {
  .main-layout {
    flex-direction: column;
  }

  .left-panel {
    width: 100%;
    min-width: 0;
    min-height: 320px;
    border-right: none;
    border-bottom: 1px solid var(--border);
  }
}
</style>
