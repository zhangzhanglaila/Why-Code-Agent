import { computed } from 'vue'
import type { StepData } from '../api/analysis'
import { useAnalysisStore } from '../store/analysisStore'

type PhaseKind = 'input' | 'setup' | 'loop' | 'branch' | 'mutation' | 'output'

export interface LogicStep { text: string; step?: number }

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
  // 多函数轨迹里辅助函数也会 return——只有全局最后一条 return（入口函数
  // 的收尾）里出现的变量才配得上"装最终结果的"。
  const returnLines = codes.filter(c => /^return\b/.test(c))
  const finalReturn = returnLines[returnLines.length - 1] || ''
  const returned = finalReturn ? new RegExp(`\\b${name}\\b`).test(finalReturn) : false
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
    filter_accumulate: '挑选并累加',
    construction: '逐步搭出结果',
    sort_transform: '排序整理',
    error: '运行出错了',
    interrupted: '运行被叫停了',
    general: '按步骤计算',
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

    const returnSteps = semanticSteps.value.filter(s => /^return\b/.test(s.code))
    const finalReturnStep = returnSteps[returnSteps.length - 1]
    if (finalReturnStep && finalReturnStep.code) {
      facts.push(`最后 ${finalReturnStep.code}`)
    }

    if (!facts.length) {
      return `${algorithmLabel.value}，共 ${steps.value.length} 步执行。`
    }
    return `${facts.join('，')}。`
  })

  // ─── 思路卡：这段代码的"想法"，而不是逐行发生了什么 ───────────────
  // 从执行轨迹检测可教学的结构（过滤收集 / 累加 / 记忆表 / 双变量推进 /
  // 求最值 / 递归），每个模式翻成一句策略；没检测到模式就不渲染卡片。
  const logicSteps = computed<LogicStep[]>(() => {
    const steps = semanticSteps.value
    if (!steps.length) return []

    // Recursion tells its own story — the waterfall shows the layers.
    // A function is recursive only when a same-name call sits on its own
    // ancestor chain (being merely called 3 times is delegation, not recursion).
    const events = (store.callGraph || []) as any[]
    const callCounts = new Map<string, number>()
    let deepest = 0
    for (const e of events) {
      callCounts.set(e.function, (callCounts.get(e.function) || 0) + 1)
      deepest = Math.max(deepest, e.depth || 0)
    }
    if (events.length) {
      const byId = new Map<number, any>()
      for (const e of events) byId.set(Number(e.call_id), e)
      let recursiveFn = ''
      for (const e of events) {
        let p = e.parent_call_id
        while (p != null && byId.has(Number(p))) {
          const parent = byId.get(Number(p))
          if (parent && parent.function === e.function) {
            recursiveFn = e.function
            break
          }
          p = parent ? parent.parent_call_id : null
        }
        if (recursiveFn) break
      }
      if (recursiveFn) {
        return [
          { text: `碰到大问题先交给小一号的自己：${recursiveFn} 调用了自己，最深套了 ${deepest} 层` },
          { text: `最简单的那一层不用再拆，直接给出答案` },
          { text: `然后每一层拿着里层的答案收尾，结果一层层传回来` },
        ]
      }
    }

    const loopPhase = phases.value.find(p => p.id === 'loop')
    if (!loopPhase || !loopPhase.steps.length) return []
    // Phases group by kind, so loop-body mutations/branches live in other
    // groups — the loop's span (first…last loop step) is what defines its body.
    const lo = Math.min(...loopPhase.steps)
    const hi = Math.max(...loopPhase.steps)
    const inLoop = steps.filter(s => s.index >= lo && s.index <= hi)
    const loopCode = inLoop.map(s => s.code)

    // `for x in xs:` and `while cond:` both make a loop; the card says how
    // the loop walks (元素逐个轮到 vs 条件成立就再来一遍).
    let loopVar = ''
    let loopSource = ''
    let whileCond = ''
    let loopHeaderStep: number | undefined
    for (const s of inLoop) {
      const m = s.code.match(/^for\s+(\w+)\s+in\s+(.+):/)
      if (m) {
        loopVar = m[1]
        loopSource = m[2].trim()
        loopHeaderStep = s.index
        break
      }
      const w = s.code.match(/^while\s+(.+):/)
      if (w) {
        whileCond = w[1].trim()
        loopHeaderStep = s.index
      }
    }
    if (!loopVar && !whileCond) return []

    const body = inLoop.filter(s => s.kind === 'mutation' || s.kind === 'branch')
    const bodyCode = body.map(s => s.code)
    const hasBranch = inLoop.some(s => s.kind === 'branch')

    const collected: { text: string; step?: number }[] = []

    // 委托：循环体里调用了本轨迹中出现过的其他函数
    const delegateMatch = (() => {
      for (const s of body) {
        for (const fname of callCounts.keys()) {
          if (fname && s.code.includes(`${fname}(`)) {
            return { fname, step: s.index }
          }
        }
      }
      return null
    })()
    // 过滤收集：分支里往列表 append
    const appendMatch = (() => {
      for (const s of body) {
        const m = s.code.match(/(\w+)\.append\(\s*(\w+)?\s*\)/)
        if (m && hasBranch) return { list: m[1], step: s.index }
      }
      return null
    })()
    if (appendMatch) {
      collected.push({
        text: `满足条件的就收进 ${appendMatch.list}，不符合的直接跳过`,
        step: appendMatch.step,
      })
    }

    // 累加：+= 或 x = x + …
    const accMatch = (() => {
      for (const s of body) {
        const m = s.code.match(/(\w+)\s*\+=/) || s.code.match(/(\w+)\s*=\s*\1\s*\+/)
        if (m) return { name: m[1], step: s.index }
      }
      return null
    })()
    if (accMatch && (!appendMatch || accMatch.name !== appendMatch.list)) {
      collected.push({ text: `需要的数顺手累加进 ${accMatch.name}`, step: accMatch.step })
    }

    // 计数：counts[word] = counts.get(word, 0) + 1 —— 每碰到一次加一
    const countMatch = (() => {
      for (const s of body) {
        const m = s.code.match(/^(\w+)\s*\[[^\]]+\]\s*=\s*.*\+\s*1/)
        if (m && !s.code.match(/append/)) return { name: m[1], step: s.index }
      }
      return null
    })()
    if (countMatch) {
      collected.push({
        text: `每碰到一次，就在 ${countMatch.name} 里给它的计数加一`,
        step: countMatch.step,
      })
    }

    // 记忆表：按下标写某个对照表变量（之后还会读它）
    const memoRole = variableRoles.value.find(v => v.role.includes('对照表'))
    const memoWrite = (() => {
      for (const s of body) {
        const m = s.code.match(/^(\w+)\s*\[[^\]]+\]\s*=/)
        if (m && memoRole && m[1] === memoRole.name) return { name: m[1], step: s.index }
      }
      return null
    })()
    if (memoWrite) {
      collected.push({ text: `刚算出的结果存进 ${memoWrite.name}，之后要直接查它`, step: memoWrite.step })
    }

    // 双变量推进：a, b = b, …（两个旧值一起决定两个新值）
    const pairMatch = (() => {
      for (const s of body) {
        const m = s.code.match(/^(\w+),\s*(\w+)\s*=\s*(\w+),\s*(.+)$/)
        if (m) return { a: m[1], b: m[2], step: s.index }
      }
      return null
    })()
    if (pairMatch) {
      collected.push({
        text: `${pairMatch.a}、${pairMatch.b} 搭配着往前走：一个接过旧值，一个长出下一个`,
        step: pairMatch.step,
      })
    }

    // 求最值：分支条件是和某个变量比大小
    const bestMatch = (() => {
      for (const s of body.filter(x => x.kind === 'branch')) {
        const m = s.code.match(/^if\s+\w+\s*(>)\s*(\w+)/) || s.code.match(/^if\s+\w+\s*(<)\s*(\w+)/)
        if (m) return { op: m[1], step: s.index }
      }
      return null
    })()
    if (bestMatch && !appendMatch) {
      collected.push({
        text: bestMatch.op === '>'
          ? `目前最大的记下来，碰到更大的就替换`
          : `目前最小的记下来，碰到更小的就替换`,
        step: bestMatch.step,
      })
    }

    const result = variableRoles.value.find(v => v.role === '装最终结果的')
    const out: LogicStep[] = []
    out.push(
      loopVar
        ? { text: `一遍走过 ${loopSource || '所有元素'}：${loopVar} 逐个轮到`, step: loopHeaderStep }
        : { text: `只要 ${whileCond} 还成立，就再来一遍`, step: loopHeaderStep },
    )
    // A while loop usually walks a counter toward its limit (`i -= 1` /
    // `i += 1`); naming that is the loop-specific half of the strategy.
    if (whileCond && !pairMatch) {
      const stepMatch = (() => {
        for (const s of body) {
          const m = s.code.match(/^(\w+)\s*(\+=|-=|\+\s*1|-\s*1)\s*\S+/)
          if (m) return { name: m[1], op: m[2].startsWith('-') ? '减小' : '增大', step: s.index }
        }
        return null
      })()
      if (stepMatch) {
        collected.unshift({
          text: `每圈让 ${stepMatch.name} ${stepMatch.op}一点，直到条件不再成立`,
          step: stepMatch.step,
        })
      }
    }
    out.push(...collected.slice(0, 2))
    if (result) {
      out.push({ text: `最后把 ${result.name} 交出去` })
    }
    return out.slice(0, 4)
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
    logicSteps,
  }
}
