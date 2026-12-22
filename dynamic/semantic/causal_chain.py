"""Causal Chain Engine — SSA-like versioned causal chain engine.

Key upgrade: each variable assignment creates a new VERSION.
x = 1  ->  x#1
x = 2  ->  x#2
x = 3  ->  x#3

Edges connect specific versions: x#1 -> y#1, x#2 -> z#1
This eliminates ambiguity in loops, reassignment, and mutation.
"""

from __future__ import annotations
import re
from collections import Counter
from typing import List, Dict, Any, Optional


class CausalChainEngine:
    """SSA-like versioned causal chain engine."""

    PYTHON_KEYWORDS = {
        'if', 'else', 'elif', 'for', 'while', 'return', 'def', 'class',
        'import', 'from', 'as', 'with', 'try', 'except', 'finally',
        'and', 'or', 'not', 'in', 'is', 'True', 'False', 'None',
        'range', 'len', 'int', 'str', 'float', 'list', 'dict', 'set',
        'sorted', 'sum', 'min', 'max', 'abs', 'append', 'extend',
        'print', 'type', 'isinstance', 'enumerate', 'zip', 'map', 'filter',
    }

    @staticmethod
    def _readable_value(snap: Optional[Dict[str, Any]]) -> str:
        """Variable value for a sentence: turn `<Node object>` into `Node(3)`
        when the snapshot carries the object's attributes."""
        if not snap:
            return ''
        val = snap.get('value', '') or ''
        attrs = snap.get('attrs')
        if attrs and isinstance(val, str) and val.startswith('<') and val.endswith(' object>'):
            tname = snap.get('type') or val[1:].split(' ', 1)[0]
            if 'val' in attrs:
                return f"{tname}({attrs['val']})"
            inner = ', '.join(f'{k}={v}' for k, v in list(attrs.items())[:3])
            return f'{tname}({inner})' if inner else tname
        return val

    @staticmethod
    def build_dependency_graph(steps: List[Dict[str, Any]], block_meta: dict = None) -> dict:
        """Build SSA-like versioned dependency graph."""
        versions = {}
        current_version = {}
        var_version_count = {}
        step_versions = {}
        edges = []
        control_edges = []
        if block_meta is None:
            block_meta = {}

        for step in steps:
            idx = step.get('index', 0)
            code = step.get('code', '').strip()
            changed = step.get('changed', [])
            new_vars = step.get('new_vars', [])
            all_vars = list((step.get('vars') or {}).keys())
            line = step.get('line', 0)

            writes = list(set(changed + new_vars))
            write_set = set(writes)

            parts = code.split('=', 1)
            rhs = parts[1] if len(parts) > 1 else code
            rhs_tokens = set(re.findall(r'\b([a-zA-Z_]\w*)\b', rhs))
            read_vars = [v for v in all_vars if v in rhs_tokens and v not in CausalChainEngine.PYTHON_KEYWORDS]

            read_versions = []
            for v in read_vars:
                ver = current_version.get(v)
                if ver:
                    read_versions.append(ver)

            write_versions = []
            for v in writes:
                count = var_version_count.get(v, 0) + 1
                var_version_count[v] = count
                ver_name = f'{v}#{count}'
                current_version[v] = ver_name
                write_versions.append(ver_name)

                val = CausalChainEngine._readable_value(
                    (step.get('vars') or {}).get(v),
                )
                if val == '':
                    # Some writes (for-loop variables, in-line mutations) only
                    # become visible in the next snapshot — backfill from the
                    # steps that follow.
                    for later in steps[idx + 1:]:
                        later_snap = (later.get('vars') or {}).get(v)
                        if later_snap and later_snap.get('value', '') != '':
                            val = CausalChainEngine._readable_value(later_snap)
                            break
                versions[ver_name] = {
                    'var': v, 'version': count, 'step': idx,
                    'value': val, 'code': code, 'line': line,
                }

            step_versions[idx] = {
                'reads': read_versions, 'writes': write_versions,
                'code': code, 'line': line,
            }

            for rv in read_versions:
                for wv in write_versions:
                    edges.append({
                        'from': rv, 'to': wv,
                        'step_from': versions[rv]['step'], 'step_to': idx,
                        'type': 'data_flow',
                    })

            block_id = step.get('block_id', 0)
            if block_id and block_meta:
                block_info = block_meta.get(block_id, {})
                cond_step = block_info.get('condition_step', -1)
                if cond_step >= 0 and cond_step != idx:
                    cond_code = steps[cond_step].get('code', '') if cond_step < len(steps) else ''
                    cond_reads = step_versions.get(cond_step, {}).get('reads', [])
                    control_edges.append({
                        'condition_step': cond_step, 'branch_step': idx,
                        'condition_code': cond_code, 'condition_reads': cond_reads,
                        'block_id': block_id,
                    })

        return {
            'versions': versions, 'current_version': current_version,
            'var_version_count': var_version_count, 'step_versions': step_versions,
            'edges': edges, 'control_edges': control_edges,
        }

    @staticmethod
    def backward_slice(
        target_step: int, target_var: str, dep_graph: dict, max_depth: int = 20,
        is_exception: bool = False,
    ) -> list:
        """Backward slice using SSA versioned graph.

        Roles depend on the outcome: an exception flow marks its ends
        root_cause/failure_point; a normal run marks them origin/result —
        calling a working function's first assignment its "root cause" is
        meaningless.
        """
        versions = dep_graph['versions']
        edges = dep_graph['edges']
        current_version = dep_graph['current_version']

        target_ver = None
        for ver_name, ver_meta in sorted(versions.items(), key=lambda x: -x[1]['step']):
            if ver_meta['var'] == target_var and ver_meta['step'] <= target_step:
                target_ver = ver_name
                break

        if not target_ver:
            target_ver = current_version.get(target_var)
        if not target_ver:
            return []

        reverse = {}
        for e in edges:
            if e['to'] not in reverse:
                reverse[e['to']] = []
            reverse[e['to']].append(e)

        visited = set()
        chain = []
        queue = [(target_ver, 0)]
        visited.add(target_ver)

        while queue:
            ver_name, depth = queue.pop(0)
            if depth > max_depth:
                continue

            ver_meta = versions.get(ver_name)
            if not ver_meta:
                continue

            chain.append({
                'step': ver_meta['step'], 'var': ver_meta['var'],
                'version': ver_name, 'value': ver_meta['value'],
                'code': ver_meta['code'], 'line': ver_meta['line'],
                'depth': depth,
                'role': 'root' if depth == 0 else 'contributor',
            })

            for e in reverse.get(ver_name, []):
                from_ver = e['from']
                if from_ver not in visited:
                    visited.add(from_ver)
                    queue.append((from_ver, depth + 1))

        chain.sort(key=lambda x: x['step'])
        if chain:
            if is_exception:
                chain[-1]['role'] = 'failure_point'
                chain[0]['role'] = 'root_cause'
            else:
                chain[-1]['role'] = 'result'
                chain[0]['role'] = 'origin'
        return chain

    @staticmethod
    def detect_failure_point(steps: List[Dict[str, Any]],
                             error: Optional[dict] = None,
                             limit_reason: Optional[str] = None) -> Optional[dict]:
        """Detect the failure point in execution."""
        if not steps:
            return None

        # A real exception the recorder caught is authoritative: report the
        # exact line that raised, not a guess from the last few lines.
        if error:
            step = None
            if error.get('step') is not None:
                for s in steps:
                    if s.get('index') == error['step']:
                        step = s
                        break
            if step is None and error.get('line') is not None:
                for s in reversed(steps):
                    if s.get('line') == error['line']:
                        step = s
                        break
            if step is None:
                step = steps[-1]
            return {
                'type': 'exception', 'step': step.get('index', 0),
                'code': step.get('code', ''), 'line': step.get('line', error.get('line', 0)),
                'error_type': error.get('type', 'Error'),
                'message': error.get('message', ''),
                'vars': list((step.get('vars') or {}).keys()),
                'ast_reads': step.get('ast_reads', []),
            }

        if limit_reason:
            last_step = steps[-1]
            return {
                'type': 'limit', 'reason': limit_reason,
                'step': last_step.get('index', 0),
                'code': last_step.get('code', ''),
                'line': last_step.get('line', 0),
                'vars': list((last_step.get('vars') or {}).keys()),
                'ast_reads': last_step.get('ast_reads', []),
            }

        last_step = steps[-1]
        code = last_step.get('code', '')

        if 'return' in code:
            return_vars = list((last_step.get('vars') or {}).keys())
            return {
                'type': 'return', 'step': last_step.get('index', 0),
                'code': code, 'line': last_step.get('line', 0), 'vars': return_vars,
                'ast_reads': last_step.get('ast_reads', []),
            }

        for step in reversed(steps[-5:]):
            code = step.get('code', '')
            if 'Error' in code or 'raise' in code or 'except' in code:
                return {
                    'type': 'exception', 'step': step.get('index', 0),
                    'code': code, 'line': step.get('line', 0),
                }

        return {
            'type': 'end', 'step': last_step.get('index', 0),
            'code': code, 'line': last_step.get('line', 0),
        }

    @staticmethod
    def analyze(steps: List[Dict[str, Any]], focus_var: str = '', block_meta: dict = None,
                error: Optional[dict] = None,
                limit_reason: Optional[str] = None) -> dict:
        """Full causal chain analysis with SSA versioning."""
        if not steps:
            return {'success': False, 'error': 'No steps to analyze'}

        dep_graph = CausalChainEngine.build_dependency_graph(steps, block_meta=block_meta)
        edges = dep_graph.get('edges', [])

        failure = CausalChainEngine.detect_failure_point(
            steps, error=error, limit_reason=limit_reason,
        )
        if not failure:
            return {'success': False, 'error': 'Could not detect failure point'}

        if focus_var:
            target_var = focus_var
        elif failure.get('type') == 'return' and failure.get('ast_reads'):
            # The returned variable is the meaningful end of the story —
            # `return memo` should trace memo, not whatever key happens to be
            # last in the locals dict.
            target_var = failure['ast_reads'][-1]
        elif failure.get('type') == 'limit':
            # The loop never finished — there is no meaningful final variable
            # to trace; the sentences explain the stop directly.
            target_var = ''
        elif failure.get('type') == 'exception' and failure.get('ast_reads'):
            target_var = failure['ast_reads'][-1]
        elif failure.get('vars'):
            target_var = failure['vars'][-1]
        else:
            recent_vars = {}
            for step in steps[-5:]:
                for v in step.get('changed', []) + step.get('new_vars', []):
                    recent_vars[v] = recent_vars.get(v, 0) + 1
            if recent_vars:
                target_var = max(recent_vars, key=recent_vars.get)
            elif error:
                # Raised before any variable existed (e.g. a deque() import
                # issue in the first line) — still explain the failure.
                target_var = ''
            else:
                return {'success': False, 'error': 'Could not determine target variable'}

        chain = CausalChainEngine.backward_slice(
            failure['step'], target_var, dep_graph,
            is_exception=failure.get('type') == 'exception',
        ) if target_var else []

        is_exception = failure.get('type') == 'exception'

        def disp(name: str) -> str:
            # SSA version suffixes (a#3) are internal bookkeeping — display
            # the plain variable name.
            return name.split('#', 1)[0]

        def short(value: str, max_len: int = 30) -> str:
            value = str(value)
            return value if len(value) <= max_len else value[:max_len] + '…'

        def var_list(names: List[str]) -> str:
            return '、'.join(dict.fromkeys(names))

        def link_preds(link: dict) -> List[str]:
            ver = link.get('version', link['var'])
            return [disp(p) for p in edge_lookup.get(ver, []) if p in chain_versions]

        edge_lookup: Dict[str, list] = {}
        for e in edges:
            edge_lookup.setdefault(e['to'], []).append(e['from'])

        chain_versions = {link.get('version', link['var']) for link in chain}

        sentences: List[str] = []
        total = len(chain)

        if is_exception:
            kind = failure.get('error_type') or '错误'
            msg = failure.get('message') or ''
            line = failure.get('line')
            where = f'第 {line} 行' if line else '某一行'
            sentences.append(
                f'出问题的地方：{where} {short(failure.get("code", ""), 60).strip()}'
                f' —— 抛出了 {kind}' + (f'：{msg}' if msg else '') + '。'
            )
            if total == 1:
                only = chain[0]
                sentences.append(
                    f'原因是 {disp(only["var"])} = {short(only.get("value"))}'
                    f'（第 {only["step"]} 步）。'
                )
            elif total > 1:
                first, last = chain[0], chain[-1]
                sentences.append(
                    f'根因：{disp(first["var"])} 一开始的值是 {short(first.get("value"))}'
                    f'（第 {first["step"]} 步，第 {first["line"]} 行）'
                )
                middle = chain[1:-1]
                grouped: Dict[str, list] = {}
                for link in middle:
                    grouped.setdefault(link.get('code'), []).append(link)
                for code, seg in grouped.items():
                    vars_in = var_list([disp(l['var']) for l in seg])
                    if len(seg) == 1:
                        sentences.append(f'{vars_in} 更新为 {short(seg[0].get("value"))}（第 {seg[0]["step"]} 步）')
                    else:
                        sentences.append(
                            f'更新了 {len(seg)} 次（第 {seg[0]["step"]}–{seg[-1]["step"]} 步）：{vars_in}'
                        )
                preds = var_list(link_preds(last))
                if preds:
                    sentences.append(f'出问题的地方：{disp(last["var"])}（来自 {preds}，第 {last["step"]} 步）')
                else:
                    sentences.append(f'出问题的地方：{disp(last["var"])}（第 {last["step"]} 步）')
        elif failure.get('type') == 'limit':
            sentences.append(
                f'程序跑到第 {failure["step"]} 步还没结束，被叫停了 —— 很可能是循环停不下来，'
                f'这里只显示前面跑到的部分。'
            )
        elif total == 0:
            sentences.append(
                f'最后执行的是第 {failure.get("line", "?")} 行：'
                f'{short(failure.get("code", ""), 60).strip()}'
            )
        elif total == 1:
            only = chain[0]
            sentences.append(f'结果 {disp(only["var"])} = {short(only.get("value"))}。')
        else:
            # 健康运行：三几句话讲完，不报步数、不贴原始代码，
            # 循环里逐版本重复的链接折叠成一句。
            first, last = chain[0], chain[-1]
            origins = [
                (disp(l['var']), short(l.get('value')))
                for l in chain if l.get('step') == first['step']
            ]
            sentences.append('起点：' + '、'.join(f'{n} = {v}' for n, v in origins) + '。')

            middle = [l for l in chain[1:-1] if l.get('step') != first['step']]
            # Loop bodies interleave (s → passed → s → passed…), so adjacency
            # can't group them. Group by the code line instead: a line that
            # runs 3+ times is loop-body work and collapses into one sentence.
            code_counts = Counter(l.get('code') for l in middle)
            repeated_codes = {c for c, n in code_counts.items() if n >= 3}
            repeated_vars = var_list([
                disp(l['var']) for l in middle if l.get('code') in repeated_codes
            ])
            if repeated_vars:
                sentences.append(f'循环里反复更新 {repeated_vars}。')
            for link in middle:
                if link.get('code') in repeated_codes:
                    continue
                if link.get('value'):
                    sentences.append(f'{disp(link["var"])} 更新为 {short(link["value"])}。')
                else:
                    sentences.append(f'{disp(link["var"])} 被更新。')

            preds = var_list(link_preds(last))
            if preds:
                sentences.append(f'最终结果 {disp(last["var"])} 来自 {preds}。')
            else:
                sentences.append(f'最终结果 {disp(last["var"])}（{short(last.get("value"))}）。')

        causal_distance = len(chain)

        divergence = None
        if is_exception:
            # A zero/empty value is only suspicious when something failed;
            # flagging it on a healthy run is noise.
            for i, link in enumerate(chain):
                val = link.get('value', '')
                if val in ('None', '', '[]', '{}', '0', 'False') and i > 0:
                    divergence = link
                    break

        fan_in: Dict[str, int] = {}
        for e in edges:
            fan_in[e['to']] = fan_in.get(e['to'], 0) + 1

        return {
            'success': True, 'failure_point': failure, 'target_var': target_var,
            'causal_chain': chain, 'causal_sentences': sentences,
            'causal_distance': causal_distance, 'divergence_point': divergence,
            'control_edges': dep_graph.get('control_edges', []),
            'graph_stats': {
                'total_edges': len(edges),
                'unique_vars': len(dep_graph.get('versions', {})),
                'max_fan_in': max(fan_in.values(), default=0),
                'versioned': True,
            },
        }
