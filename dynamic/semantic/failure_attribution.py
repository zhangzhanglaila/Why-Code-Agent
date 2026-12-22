"""Failure Attribution — Analyzes execution timeline to detect WHY something went wrong.

Detects:
- State invariant violations
- Recursion termination failures
- Stale mutations (write-only variables)
- Infinite loops (repeating state)
- Unexpected control flow divergence

All user-facing text is plain Chinese: this report is read by people who
do not read code.
"""

from __future__ import annotations
import re
from typing import List, Dict, Any

_SEVERITY_ORDER = ['healthy', 'warning', 'error', 'critical']


def _worse(current: str, candidate: str) -> str:
    return candidate if _SEVERITY_ORDER.index(candidate) > _SEVERITY_ORDER.index(current) else current


class FailureAttribution:
    """Analyzes execution timeline to detect WHY something went wrong."""

    @staticmethod
    def analyze(steps: List[Dict[str, Any]], error: dict | None = None,
                limit_reason: str | None = None) -> dict:
        if not steps and not error:
            return {'success': False, 'error': 'No steps to analyze'}

        findings = []
        severity = 'healthy'
        error_step = None
        if error and error.get('step') is not None:
            error_step = error['step']

        # 0. The recorded code raised. Report it in plain words at the exact
        # line instead of letting the generic heuristics below guess.
        if error:
            severity = _worse(severity, 'critical')
            kind = error.get('type') or 'Error'
            msg = error.get('message') or ''
            line = error.get('line')
            where = f'第 {line} 行' if line else '某一行'
            findings.append({
                'type': 'exception',
                'severity': 'critical',
                'title': f'{where}出错了',
                'description': f'跑到{where}时，代码自己抛出了一个错误：{kind}'
                               + (f' —— {msg}' if msg else '') + '。',
                'steps': [error_step] if error_step is not None else [],
                'suggestion': '看这一行（以及它用到的变量）当时的值，通常就能发现哪里不对。',
            })

        if limit_reason:
            severity = _worse(severity, 'error')
            if limit_reason == 'time':
                findings.append({
                    'type': 'infinite_loop',
                    'severity': 'error',
                    'title': '跑得太久，被叫停了',
                    'description': '代码跑了很久还没结束，很可能是循环停不下来（或者要算的东西太多）。'
                                   '这里只显示前面跑到的部分。',
                    'steps': list(range(max(0, len(steps) - 10), len(steps))),
                    'suggestion': '检查循环的结束条件，确认循环真的在往前走。',
                })
            else:
                findings.append({
                    'type': 'infinite_loop',
                    'severity': 'error',
                    'title': '步数多到不像话，被叫停了',
                    'description': '执行步数超过了上限，像是循环停不下来，这里只显示前面跑到的部分。',
                    'steps': list(range(max(0, len(steps) - 10), len(steps))),
                    'suggestion': '检查循环的结束条件，确认循环真的在往前走。',
                })

        # A run that ends in a return statement CANNOT contain an unterminated
        # dead loop — it came back. Only runs that end mid-execution (timeout,
        # kill, endless script) qualify for stall detection. Without this,
        # the quiet wind-down steps before a normal return get flagged.
        last_code = (steps[-1].get('code') or '').strip() if steps else ''
        ended_normally = last_code.startswith('return') or error_step is not None
        if limit_reason:
            ended_normally = True  # already explained above

        # 1. Detect infinite loops. A dead loop means the SAME frame spins in
        # place: consecutive steps with an unchanged variable state and no
        # nested call in between. Grouping by call frame first, then requiring
        # the repeated states to be consecutive, keeps correct recursion
        # frames (whose locals legitimately repeat between child calls) from
        # being flagged.
        stalled_runs: Dict[tuple, list] = {}
        if not ended_normally:
            run_key = None          # (call_id, state hash) of the current run
            run_indices: list = []
            for step in steps:
                vars_snapshot = tuple(sorted(
                    (k, str(v.get('value', '')))
                    for k, v in (step.get('vars') or {}).items()
                ))
                key = (step.get('call_id', 0), hash(vars_snapshot))
                if key == run_key:
                    run_indices.append(step.get('index', 0))
                else:
                    if len(run_indices) >= 3:
                        stalled_runs.setdefault(run_key, run_indices)
                    run_key = key
                    run_indices = [step.get('index', 0)]
            if len(run_indices) >= 3:
                stalled_runs.setdefault(run_key, run_indices)

        for key, indices in stalled_runs.items():
            severity = _worse(severity, 'error')
            findings.append({
                'type': 'infinite_loop',
                'severity': 'error',
                'title': '像是死循环',
                'description': f'第 {indices[:5]} 步连续原地踏步，状态一模一样 —— 照这样下去循环停不下来。',
                'steps': indices[:10],
                'suggestion': '检查循环的结束条件，确认循环计数真的在往前走。',
            })

        # 2. Detect recursion without base case
        max_depth = 0
        depth_sequence = []
        for step in steps:
            d = step.get('depth', 0)
            depth_sequence.append(d)
            max_depth = max(max_depth, d)

        increases = sum(1 for i in range(1, len(depth_sequence)) if depth_sequence[i] > depth_sequence[i-1])
        decreases = sum(1 for i in range(1, len(depth_sequence)) if depth_sequence[i] < depth_sequence[i-1])

        if max_depth > 5 and decreases == 0:
            severity = _worse(severity, 'critical')
            findings.append({
                'type': 'recursion_no_base',
                'severity': 'critical',
                'title': '递归停不下来',
                'description': f'调用一层套一层，最深到了 {max_depth} 层却从没有返回 —— 缺少让它停下来的条件。',
                'steps': [i for i, d in enumerate(depth_sequence) if d > 3],
                'suggestion': '补一个"到什么时候就停"的条件。',
            })
        elif max_depth > 3 and decreases < increases * 0.3:
            severity = _worse(severity, 'warning')
            findings.append({
                'type': 'deep_recursion',
                'severity': 'warning',
                'title': '递归套得太深',
                'description': f'调用最深到 {max_depth} 层，返回的却很少 —— 层数太多可能会撑爆内存。',
                'steps': [i for i, d in enumerate(depth_sequence) if d > 3],
                'suggestion': '考虑换成循环来写，或者把中间结果记下来别重复算。',
            })

        # 3. Detect stale mutations
        var_writes: Dict[str, list] = {}
        var_reads: Dict[str, set] = {}
        for step in steps:
            changed = step.get('changed', [])
            new_vars = step.get('new_vars', [])
            code = step.get('code', '')
            idx = step.get('index', 0)
            for v in changed + new_vars:
                if v not in var_writes:
                    var_writes[v] = []
                var_writes[v].append(idx)
            all_vars = list((step.get('vars') or {}).keys())
            parts = code.split('=', 1)
            rhs = parts[1] if len(parts) > 1 else code
            for v in all_vars:
                pattern = r'\b' + re.escape(v) + r'\b'
                is_read = bool(re.search(pattern, rhs)) or (len(parts) == 1 and re.search(pattern, code))
                if is_read:
                    if v not in var_reads:
                        var_reads[v] = set()
                    var_reads[v].add(idx)

        for var, writes in var_writes.items():
            reads = var_reads.get(var, set())
            if writes and not reads and len(writes) >= 2:
                severity = _worse(severity, 'warning')
                findings.append({
                    'type': 'stale_mutation',
                    'severity': 'warning',
                    'title': f'{var} 白写了',
                    'description': f'{var} 被更新了 {len(writes)} 次，但从来没有被用过。',
                    'steps': writes[:5],
                    'suggestion': f'要么在结果里用上 {var}，要么这些更新是多余的。',
                })

        # 4. Detect type instability
        var_types: Dict[str, dict] = {}
        for step in steps:
            for name, snap in (step.get('vars') or {}).items():
                t = snap.get('type', 'unknown')
                if name not in var_types:
                    var_types[name] = {'types': set(), 'steps': []}
                if t not in var_types[name]['types']:
                    var_types[name]['types'].add(t)
                    var_types[name]['steps'].append(step.get('index', 0))

        _TYPE_NAMES = {'int': '整数', 'float': '小数', 'str': '文本', 'list': '列表',
                       'dict': '字典', 'set': '集合', 'tuple': '元组', 'bool': '真假值',
                       'NoneType': '空值'}
        _BUILTIN_TYPES = {'int', 'float', 'str', 'list', 'dict', 'set', 'tuple', 'bool',
                          'bytes', 'complex', 'frozenset', 'range'}

        def _acceptable_type_pair(a: str, b: str) -> bool:
            pair = (a, b)
            acceptable = {('int', 'float'), ('float', 'int'), ('NoneType', 'int'), ('NoneType', 'str')}
            if pair in acceptable or (b, a) in acceptable:
                return True
            # A pointer/node variable that becomes empty at the end of a walk
            # (`current = current.next` reaching None) is how linked lists end,
            # not a type bug.
            if 'NoneType' in pair:
                other = a if b == 'NoneType' else b
                return other not in _BUILTIN_TYPES and other not in _TYPE_NAMES
            return False

        for name, info in var_types.items():
            if len(info['types']) > 1:
                type_list = list(info['types'])
                pair = (type_list[0], type_list[1]) if len(type_list) == 2 else None
                if pair and not _acceptable_type_pair(*pair):
                    severity = _worse(severity, 'warning')
                    type_names = ' → '.join(_TYPE_NAMES.get(t, t) for t in type_list)
                    findings.append({
                        'type': 'type_instability',
                        'severity': 'warning',
                        'title': f'{name} 一会是一种东西，一会是另一种',
                        'description': f'{name} 的类型从 {type_names} 变来变去，容易出意外的错。',
                        'steps': info['steps'][:5],
                        'suggestion': f'让 {name} 自始至终装同一种东西。',
                    })

        # 5. Performance anomalies
        if len(steps) > 100:
            severity = _worse(severity, 'warning')
            findings.append({
                'type': 'performance',
                'severity': 'warning',
                'title': '步数特别多',
                'description': f'这次运行一共 {len(steps)} 步 —— 可能是办法不够快。',
                'steps': [],
                'suggestion': '看看能不能少算重复的、提前收工，或者换个更省事的存法。',
            })

        # Generate summary
        if not findings:
            summary = '这次运行一切正常，没发现可疑的地方。'
        else:
            critical = sum(1 for f in findings if f['severity'] == 'critical')
            errors = sum(1 for f in findings if f['severity'] == 'error')
            warnings = sum(1 for f in findings if f['severity'] == 'warning')
            parts = []
            if critical: parts.append(f'{critical} 个严重问题')
            if errors: parts.append(f'{errors} 个错误')
            if warnings: parts.append(f'{warnings} 个可疑点')
            summary = f'发现 {"、".join(parts)}，这次运行可能有问题。'

        return {
            'success': True,
            'severity': severity,
            'summary': summary,
            'findings': findings,
            'total_steps': len(steps),
            'max_depth': max_depth,
        }
