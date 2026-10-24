import { computed } from 'vue'
import type { StepData } from '../api/analysis'
import { useAnalysisStore } from '../store/analysisStore'

type PhaseKind = 'input' | 'setup' | 'loop' | 'branch' | 'mutation' | 'output'

export interface SemanticPhase {
  id: PhaseKind
  title: string
  summary: string
  color: string
  steps: number[]
  lines: number[]
  variables: string[]
  signals: string[]
}

export interface SemanticStep {
  index: number
  line: number
  code: string
  kind: PhaseKind
  title: string
  variables: string[]
  reads: string[]
  writes: string[]
  evidence: string
}

export interface VariableRole {
  name: string
  role: string
  confidence: number
  changes: number
  reads: number
  firstStep: number
  lastStep: number
  firstValue: string
  lastValue: string
  evidence: string[]
  color: string
}

export interface SemanticMetric {
  label: string
  value: string | number
}

export interface SemanticLink {
  from: number
  to: number
  variable: string
}

interface VarStats {
  name: string
  changes: number
  reads: number
  firstStep: number
  lastStep: number
  firstValue: string
  lastValue: string
  values: string[]
  evidence: string[]
  loopWrites: number
}

const PHASE_META: Record<PhaseKind, { title: string; summary: string; color: string }> = {
  input: { title: '一开始就有', summary: '代码开工前就准备好的数和材料', color: '#2563eb' },
  setup: { title: '做准备', summary: '先把要用的盒子、计数器摆好', color: '#7c3aed' },
  loop: { title: '一圈一圈循环', summary: '同样的事情重复做，每圈推进一点', color: '#0891b2' },
  branch: { title: '看情况选择', summary: '满足条件才做，不满足就跳过', color: '#d97706' },
  mutation: { title: '不断更新', summary: '往盒子里放数、改数，内容一直变', color: '#059669' },
  output: { title: '交出结果', summary: '把最终的答案交出来', color: '#dc2626' },
}

const BUILTINS = new Set([
  'if', 'else', 'elif', 'for', 'while', 'return', 'def', 'class', 'import', 'from', 'as',
  'with', 'try', 'except', 'finally', 'raise', 'pass', 'break', 'continue', 'and', 'or',
  'not', 'in', 'is', 'True', 'False', 'None', 'range', 'len', 'int', 'str', 'float',
  'list', 'dict', 'set', 'tuple', 'print', 'append', 'extend', 'sorted', 'reversed',
  'enumerate', 'zip', 'map', 'filter', 'sum', 'min', 'max', 'abs', 'type', 'isinstance',
  'self', 'cls', 'super', 'lambda', 'yield', 'global', 'nonlocal', 'key', 'item', 'value',
])

function cleanCode(code?: string): string {
  return String(code || '').trim()
}

function valueOf(raw: unknown): string {
  if (raw == null) return ''
  if (typeof raw === 'object' && 'value' in (raw as any)) return String((raw as any).value)
  return String(raw)
}

function unique<T>(items: T[]): T[] {
  return [...new Set(items)]
}

function extractIdentifiers(code: string): string[] {
  return unique((code.match(/\b[a-zA-Z_]\w*\b/g) || []).filter(x => !BUILTINS.has(x)))
}

function isAssignment(code: string): boolean {
  return /(^|[^=!<>])=([^=>]|$)/.test(code) || /\+=|-=|\*=|\/=|%=/.test(code)
}

function classifyStep(step: StepData, position: number): PhaseKind {
  const code = cleanCode(step.code)
  const writes = unique([...(step.changed || []), ...(step.new_vars || [])])
  if (position === 0 && !writes.length) return 'input'
  if (/^return\b/.test(code)) return 'output'
  if (/^(if|elif)\b|^else\b|^try\b|^except\b/.test(code)) return 'branch'
  if (/^(for|while)\b/.test(code) || /\bcontinue\b|\bbreak\b/.test(code)) return 'loop'
  if (/\.(append|extend|insert|pop|add|remove|update)\s*\(/.test(code)) return 'mutation'
  if (/\[[^\]]+\]\s*=/.test(code) || /\.\w+\s*=/.test(code)) return 'mutation'
  if (writes.length && (position <= 2 || step.new_vars?.length)) return 'setup'
  if (writes.length || isAssignment(code)) return 'mutation'
  return 'loop'
}

function stepTitle(kind: PhaseKind, code: string): string {
  if (kind === 'input') return '函数开工'
  if (kind === 'setup') return '做准备'
  if (kind === 'loop') return '循环推进'
  if (kind === 'branch') return '做判断'
  if (kind === 'output') return '交出结果'
  if (/\[[^\]]+\]\s*=/.test(code)) return '往结果里放'
  if (/\+=|-=|\*=|\/=|%=/.test(code)) return '累加'
  if (/,.*=.*,\s*/.test(code)) return '同时更新'
  return '更新值'
}

function inferReads(step: StepData, writes: string[]): string[] {
  const vars = Object.keys(step.vars || {})
  const writeSet = new Set(writes)
  return extractIdentifiers(cleanCode(step.code)).filter(name => vars.includes(name) && !writeSet.has(name))
}

function evidenceFor(kind: PhaseKind, step: StepData, reads: string[], writes: string[]): string {
  if (kind === 'input') return `第 ${step.index} 步：开工`
  if (kind === 'output') return `第 ${step.index} 步：交出 ${cleanCode(step.code).replace(/^return\s*/, '') || '结果'}`
  if (kind === 'branch') return `第 ${step.index} 步：看 ${reads.join('、') || '当前情况'} 决定走哪边`
  if (kind === 'loop') return `第 ${step.index} 步：循环推进`
  if (kind === 'setup') return `第 ${step.index} 步：新建 ${writes.join('、') || '初始状态'}`
  return `第 ${step.index} 步：更新 ${writes.join('、') || '运行状态'}`
}

function roleColor(role: string): string {
  if (role.includes('越滚')) return '#059669'
  if (role.includes('循环计数')) return '#0891b2'
  if (role.includes('装最终')) return '#dc2626'
  if (role.includes('对照表')) return '#7c3aed'
  if (role.includes('指针')) return '#2563eb'
  if (role.includes('集合')) return '#9333ea'
  return '#475569'
}

function inferVariableRole(name: string, stats: VarStats, steps: StepData[]): { role: string; confidence: number; evidence: string[] } {
  const evidence = [...stats.evidence]
  const lower = name.toLowerCase()
  const last = stats.lastValue
  const codes = steps.map(s => cleanCode(s.code))
  const writesInLoop = stats.loopWrites > 0
  const returned = codes.some(c => new RegExp(`^return\\b.*\\b${name}\\b`).test(c))
  const iterated = codes.some(c => new RegExp(`^for\\s+${name}\\b`).test(c))
  const indexedWrite = codes.some(c => new RegExp(`\\b${name}\\s*\\[`).test(c))
  const pointerMove = codes.some(c => new RegExp(`\\b${name}\\s*=\\s*\\b${name}\\.`).test(c))

  if (returned) {
    evidence.push('最后被 return 交了出去')
    return { role: '装最终结果的', confidence: 0.95, evidence }
  }
  if (/memo|cache|dp|table|map|dict/.test(lower) || indexedWrite || /^\{/.test(last)) {
    evidence.push(indexedWrite ? '按下标往里放东西' : '长得像一个键对应一个值的表')
    return { role: '键值对照表', confidence: 0.9, evidence }
  }
  if (/visited|seen|set/.test(lower) || /^set\(|^\{.*\}$/.test(last)) {
    evidence.push('用来收集一批不重复的东西')
    return { role: '去重集合', confidence: 0.84, evidence }
  }
  if (/node|cur|curr|current|head|tail|root|left|right|next/.test(lower) || pointerMove) {
    evidence.push(pointerMove ? '顺着链条自己往前挪' : '名字像遍历用的指针')
    return { role: '往后挪的指针', confidence: 0.86, evidence }
  }
  if (iterated) {
    evidence.push('是 for 循环里的计数')
    return { role: '循环计数', confidence: 0.92, evidence }
  }
  if (stats.changes >= 2 && writesInLoop && /^-?\d+(\.\d+)?$/.test(last)) {
    evidence.push('在循环里一次次变大或变小')
    return { role: '越滚越大的数', confidence: 0.9, evidence }
  }
  if (stats.changes >= 2 && writesInLoop) {
    evidence.push('在循环里反复更新')
    return { role: '不断更新的值', confidence: 0.78, evidence }
  }
  if (/^\[/.test(last) || /^\(/.test(last)) {
    evidence.push('最终是一串数据')
    return { role: '一串数据', confidence: 0.72, evidence }
  }
  if (stats.changes > 0) {
    evidence.push('运行过程中被写入过')
    return { role: '中间值', confidence: 0.65, evidence }
  }
  evidence.push('只被读取，没被改动')
  return { role: '外部输入', confidence: 0.62, evidence }
}

function buildVarStats(steps: StepData[], semanticSteps: SemanticStep[]): Map<string, VarStats> {
  const stats = new Map<string, VarStats>()

  function ensure(name: string, step: StepData): VarStats {
    if (!stats.has(name)) {
      stats.set(name, {
        name,
        changes: 0,
        reads: 0,
        firstStep: step.index,
        lastStep: step.index,
        firstValue: valueOf(step.vars?.[name]),
        lastValue: valueOf(step.vars?.[name]),
        values: [],
        evidence: [],
        loopWrites: 0,
      })
    }
    return stats.get(name)!
  }

  for (const step of steps) {
    for (const name of Object.keys(step.vars || {})) {
      const s = ensure(name, step)
      const value = valueOf(step.vars[name])
      if (!s.firstValue) s.firstValue = value
      s.lastValue = value
      s.lastStep = step.index
      if (value) s.values.push(value)
    }
  }

  const stepByIndex = new Map(semanticSteps.map(s => [s.index, s]))
  for (const step of steps) {
    const sem = stepByIndex.get(step.index)
    const writes = unique([...(step.changed || []), ...(step.new_vars || [])])
    const reads = sem?.reads || []
    for (const name of writes) {
      const s = ensure(name, step)
      s.changes++
      if (sem?.kind === 'loop' || sem?.kind === 'mutation') s.loopWrites++
      s.evidence.push(`第 ${step.index} 步更新`)
    }
    for (const name of reads) {
      const s = ensure(name, step)
      s.reads++
    }
  }

  return stats
}

export function useSemanticModel() {
  const store = useAnalysisStore()

  const steps = computed<StepData[]>(() => store.timeline || [])

  const semanticSteps = computed<SemanticStep[]>(() => {
    return steps.value.map((step, position) => {
      const writes = unique([...(step.changed || []), ...(step.new_vars || [])])
      const reads = inferReads(step, writes)
      const kind = classifyStep(step, position)
      const code = cleanCode(step.code)
      return {
        index: step.index,
        line: step.line,
        code,
        kind,
        title: stepTitle(kind, code),
        variables: unique([...writes, ...reads]),
        reads,
        writes,
        evidence: evidenceFor(kind, step, reads, writes),
      }
    })
  })

  const phases = computed<SemanticPhase[]>(() => {
    const groups = new Map<PhaseKind, SemanticStep[]>()
    for (const step of semanticSteps.value) {
      if (!groups.has(step.kind)) groups.set(step.kind, [])
      groups.get(step.kind)!.push(step)
    }

    return (Object.keys(PHASE_META) as PhaseKind[])
      .filter(kind => groups.has(kind))
      .map(kind => {
        const items = groups.get(kind)!
        const meta = PHASE_META[kind]
        const variables = unique(items.flatMap(s => s.variables)).slice(0, 8)
        const repeatedLines = unique(items.map(s => s.line).filter(Boolean))
        return {
          id: kind,
          title: meta.title,
          summary: meta.summary,
          color: meta.color,
          steps: items.map(s => s.index),
          lines: repeatedLines,
          variables,
          signals: [
            `${items.length} 个步骤`,
            repeatedLines.length ? `代码行 ${repeatedLines.join(', ')}` : '无行号',
            variables.length ? `变量 ${variables.join(', ')}` : '无变量变化',
          ],
        }
      })
  })

  const variableRoles = computed<VariableRole[]>(() => {
    const stats = buildVarStats(steps.value, semanticSteps.value)
    return [...stats.values()]
      .filter(s => s.name && !s.name.startsWith('__'))
      .map(s => {
        const inferred = inferVariableRole(s.name, s, steps.value)
        return {
          name: s.name,
          role: inferred.role,
          confidence: inferred.confidence,
          changes: s.changes,
          reads: s.reads,
          firstStep: s.firstStep,
          lastStep: s.lastStep,
          firstValue: s.firstValue,
          lastValue: s.lastValue,
          evidence: unique(inferred.evidence).slice(0, 4),
          color: roleColor(inferred.role),
        }
      })
      .sort((a, b) => b.confidence - a.confidence || b.changes - a.changes || a.name.localeCompare(b.name))
  })

  // Backend names are engineering slang — a non-programmer should never see
  // "dynamic_programming" as the headline. Map the known ones, fall back to
  // a plain phase-based label otherwise.
  const ALGORITHM_LABELS: Record<string, string> = {
    dynamic_programming: '递推积累',
    accumulate: '累加求和',
    sorting: '排序整理',
    searching: '查找筛选',
    recursion: '递归拆解',
    traversal: '逐个遍历',
    string_processing: '文本处理',
    math_sequence: '数列计算',
    data_structure_build: '搭建数据结构',
  }

  const algorithmLabel = computed(() => {
    const insight = store.insightResult?.insight
    const raw = insight?.algorithm_type
    if (raw && ALGORITHM_LABELS[raw]) return ALGORITHM_LABELS[raw]
    const hasLoop = phases.value.some(p => p.id === 'loop')
    const hasTable = variableRoles.value.some(v => v.role.includes('对照表'))
    const hasBranch = phases.value.some(p => p.id === 'branch')
    if (hasLoop && hasTable) return '循环 + 对照表'
    if (hasLoop && hasBranch) return '循环 + 看情况选择'
    if (hasLoop) return '一圈一圈循环'
    if (hasBranch) return '看情况选择'
    return '按顺序执行'
  })

  const metrics = computed<SemanticMetric[]>(() => {
    const loopLines = phases.value.find(p => p.id === 'loop')?.lines.length || 0
    const branchSteps = phases.value.find(p => p.id === 'branch')?.steps.length || 0
    const mutations = semanticSteps.value.filter(s => s.kind === 'mutation' || s.writes.length).length
    return [
      { label: '执行步数', value: steps.value.length },
      { label: '语义阶段', value: phases.value.length },
      { label: '变量角色', value: variableRoles.value.length },
      { label: '循环行数', value: loopLines },
      { label: '分支次数', value: branchSteps },
      { label: '状态更新', value: mutations },
    ]
  })

  const semanticLinks = computed<SemanticLink[]>(() => {
    const raw = store.causalEdges || []
    return raw.slice(0, 24).map((edge: any) => ({
      from: Number(edge.from),
      to: Number(edge.to),
      variable: String(edge.var || edge.variable || ''),
    }))
  })

  const hotLines = computed(() => {
    const counts = new Map<number, number>()
    for (const step of steps.value) {
      if (!step.line) continue
      counts.set(step.line, (counts.get(step.line) || 0) + 1)
    }
    return [...counts.entries()]
      .sort((a, b) => b[1] - a[1])
      .slice(0, 6)
      .map(([line, count]) => ({ line, count }))
  })

  const summary = computed(() => {
    const first = store.insightResult?.insight?.one_liner
    if (first) return first
    const mainVars = variableRoles.value.slice(0, 3).map(v => `${v.name}=${v.role}`).join('，')
    return `${algorithmLabel.value}，围绕 ${mainVars || '运行状态'} 展开。`
  })

  function shortenValue(value: unknown, max = 46): string {
    const text = String(value ?? '')
    return text.length > max ? `${text.slice(0, max)}…` : text
  }

  // One factual sentence built from what actually happened in the trace —
  // how the result variable evolved, how far the loop ran, what returned.
  // No "这段代码把输入状态送入执行流程" template filler.
  const storyLine = computed(() => {
    const roles = variableRoles.value
    const hero = roles.find(r => r.role === '结果载体')
      || roles.find(r => r.changes > 0)
      || roles[0]
    const facts: string[] = []

    if (hero && hero.firstValue !== hero.lastValue) {
      facts.push(`${hero.name} 从 ${shortenValue(hero.firstValue)} 变到 ${shortenValue(hero.lastValue)}`)
    } else if (hero) {
      facts.push(`${hero.name} 保持在 ${shortenValue(hero.lastValue)}`)
    }

    const loopPhase = phases.value.find(p => p.id === 'loop')
    if (loopPhase && loopPhase.steps.length > 1) {
      facts.push(`循环推进 ${loopPhase.steps.length} 步`)
    }

    const returnStep = semanticSteps.value.find(s => /^return\b/.test(s.code))
    if (returnStep && returnStep.code) {
      facts.push(`最后 ${returnStep.code}`)
    }

    if (!facts.length) {
      return `${algorithmLabel.value}，共 ${steps.value.length} 步执行。`
    }
    return `${facts.join('，')}。`
  })

  return {
    steps,
    semanticSteps,
    phases,
    variableRoles,
    algorithmLabel,
    metrics,
    semanticLinks,
    hotLines,
    summary,
    storyLine,
  }
}
