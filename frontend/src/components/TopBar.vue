<script setup lang="ts">
import { useAnalysisStore } from '../store/analysisStore'

const store = useAnalysisStore()
const emit = defineEmits<{
  analyze: []
  demo: [name: string]
}>()
</script>

<template>
  <div class="topbar">
    <div class="logo">
      <span class="logo-text">Why-Code-Agent</span>
      <span class="logo-tag">代码理解工作台</span>
    </div>

    <div class="actions">
      <div class="demo-group">
        <span class="demo-label">示例</span>
        <button class="btn btn-secondary btn-sm" @click="emit('demo', 'fibonacci')">Fibonacci</button>
        <button class="btn btn-secondary btn-sm" @click="emit('demo', 'factorial')">递归阶乘</button>
        <button class="btn btn-secondary btn-sm" @click="emit('demo', 'linked_list')">Linked List</button>
        <button class="btn btn-secondary btn-sm" @click="emit('demo', 'filter_sort')">Filter+Sort</button>
        <button class="btn btn-secondary btn-sm" @click="emit('demo', 'scores')">成绩过滤</button>
      </div>

      <button
        class="btn btn-primary"
        :disabled="store.loading || !store.code.trim()"
        title="Ctrl+Enter"
        @click="emit('analyze')"
      >
        {{ store.loading ? '分析中...' : '分析代码' }}
      </button>
    </div>
  </div>
</template>

<style scoped>
.topbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 10px 16px;
  background: var(--bg-card);
  border-bottom: 1px solid var(--border);
  flex-shrink: 0;
}

.logo {
  display: flex;
  align-items: baseline;
  gap: 8px;
  min-width: 200px;
}

.logo-text {
  font-size: 16px;
  font-weight: 700;
  color: var(--text);
}

.logo-tag {
  font-size: 13px;
  color: var(--text-muted);
}

.actions {
  display: flex;
  align-items: center;
  gap: 12px;
  justify-content: flex-end;
  min-width: 0;
  flex-wrap: wrap;
}

.demo-group {
  display: flex;
  align-items: center;
  gap: 6px;
}

.demo-label {
  font-size: 13px;
  color: var(--text-muted);
}

.btn-sm {
  padding: 4px 10px;
  font-size: 13px;
  font-weight: 500;
}

@media (max-width: 1100px) {
  .topbar {
    align-items: flex-start;
  }

  .actions {
    justify-content: flex-start;
  }
}
</style>
