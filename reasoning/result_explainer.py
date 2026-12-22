"""Result Explainer — produce human-readable "WHY this result" explanations.

Takes an ExecutionTimeline and a result, produces:
- One-line summary
- Step-by-step causal reasoning
- Variable lineage (where did the result value come from)
"""

from __future__ import annotations
import json
import os
from typing import Any, Dict, List, Optional, Set, Tuple

from dynamic.runtime.recorder import ExecutionTimeline, ExecutionStep


def explain_result(
    timeline: ExecutionTimeline,
    result: Any,
    func_name: str = "",
) -> dict:
    """Explain WHY a function produced this result.

    Returns structured explanation:
    {
        "summary": "one-line human-readable explanation",
        "result_value": "repr of result",
        "lineage": [step-by-step how result was computed],
        "key_variables": [variables that influenced the result],
        "critical_path": [steps that actually changed the result],
    }
    """
    result_repr = repr(result)
    steps = timeline.steps
    if not steps:
        return {"summary": f"Result: {result_repr}", "lineage": []}

    # A run that raised or was cut off has no result to explain — say that
    # plainly instead of describing a None the code never returned.
    from reasoning.insight_summarizer import (
        _abnormal_one_liner, _describe_none_ending, _display_prefix, _entry_call_id,
    )
    abnormal = _abnormal_one_liner(timeline, func_name)
    if abnormal:
        return {
            "summary": abnormal,
            "result_value": None,
            "func_name": func_name,
            "lineage": [],
            "critical_path": [],
            "total_steps": len(steps),
            "critical_steps": 0,
        }

    # Find the return step — only inside the frame the user asked about.
    # A helper's `return x * 2` is not what the entry function returned:
    # `print(foo(3))` at top level returns None, and saying it was "算出 by
    # `return x * 2`" attributes the helper's work to the caller.
    entry_cid = _entry_call_id(timeline)
    entry_steps = (
        [s for s in steps if s.call_id == entry_cid] if entry_cid is not None else steps
    )
    return_step = None
    for step in reversed(entry_steps):
        if step.code_line.strip().startswith("return"):
            return_step = step
            break

    # Count same-function frames: a recursive function returns from many nested
    # frames; its result is the product of the recursion, not of one line.
    recursion_depth = 0
    if func_name:
        recursion_depth = sum(
            1 for fc in timeline.frame_contexts.values()
            if fc.function_name == func_name
        )

    # Trace variable lineage: which variables contributed to the result?
    lineage = _trace_lineage(timeline, result, return_step)
    return_vars = _extract_return_vars(return_step) if return_step else []

    # Find critical path: steps where result-affecting variables changed
    critical_steps = _find_critical_steps(timeline, lineage)

    # Build summary
    summary = _build_summary(
        result, result_repr, lineage, critical_steps, func_name,
        return_vars=return_vars, recursion_depth=recursion_depth,
        return_code=(return_step.code_line.strip() if return_step else ""),
        none_ending=(
            _describe_none_ending(timeline, result, func_name)
            if result is None else ""
        ),
    )

    return {
        "summary": summary,
        "result_value": result_repr,
        "func_name": func_name,
        "lineage": lineage,
        "critical_path": [
            {
                "step": s.step_index,
                "file": os.path.basename(s.file_path),
                "line": s.line_number,
                "code": s.code_line,
                "what_changed": s.changed_vars,
            }
            for s in critical_steps
        ],
        "total_steps": len(steps),
        "critical_steps": len(critical_steps),
    }


def _trace_lineage(
    timeline: ExecutionTimeline,
    result: Any,
    return_step: Optional[ExecutionStep],
) -> List[dict]:
    """Trace back from result to find which variables contributed.

    Only the frame that returned is traced: in recursion every frame has its
    own `n`, and mixing them invents changes that never happened (5→4→3→2→1
    then 1→2→3→4→5 reads like one variable bouncing around).

    Traces transitive dependencies: if total depends on sorted_result
    which depends on result, we trace all three.
    """
    lineage = []
    traced_vars: Set[str] = set()

    if return_step is None:
        return lineage

    frame_id = return_step.call_id

    # Find the variable(s) in the return statement
    return_vars = _extract_return_vars(return_step)

    # BFS: trace each variable and its dependencies
    queue = list(return_vars)
    while queue:
        var_name = queue.pop(0)
        if var_name in traced_vars:
            continue
        traced_vars.add(var_name)

        history = timeline.get_variable_history(var_name, call_id=frame_id)
        if not history:
            continue

        prev_val = None
        for step_idx, snap in history:
            step = timeline.get_step(step_idx)
            if step is None:
                continue

            is_creation = prev_val is None
            is_change = prev_val is not None and snap.value_repr != prev_val

            if is_creation or is_change:
                # A loop header (`for item in arr:`) just hands out the next
                # element; the variable is not a value the result was built
                # from. The iterable it walks over still feeds the lineage.
                if step.code_line.strip().startswith("for "):
                    for other_name in _for_iterable_vars(step.code_line):
                        if other_name != var_name and other_name not in traced_vars:
                            queue.append(other_name)
                    for other_name in step.ast_reads:
                        if other_name != var_name and other_name not in traced_vars:
                            queue.append(other_name)
                    prev_val = snap.value_repr
                    continue
                lineage.append({
                    "variable": var_name,
                    "step": step_idx,
                    "line": step.line_number,
                    "code": step.code_line,
                    "value": snap.value_repr,
                    "type": snap.value_type,
                    "event": "created" if is_creation else "changed",
                    "prev_value": prev_val if is_change else None,
                })

                # Transitive dependencies: variables this line reads.
                for other_name in step.ast_reads:
                    if other_name != var_name and other_name not in traced_vars:
                        queue.append(other_name)

            prev_val = snap.value_repr

    return lineage


def _for_iterable_vars(code: str) -> List[str]:
    """Names read on the right-hand side of a `for ... in ...:` header."""
    import ast
    text = code.strip()
    if not text.startswith("for "):
        return []
    if not text.endswith(":"):
        text += ":"
    try:
        node = ast.parse(text).body[0]
    except SyntaxError:
        return []
    if not isinstance(node, ast.For):
        return []
    names: List[str] = []
    for sub in ast.walk(node.iter):
        if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load):
            if sub.id not in names:
                names.append(sub.id)
    return names


def _extract_return_vars(step: ExecutionStep) -> List[str]:
    """Extract variable names from a return statement (AST, not substrings —
    `counts` inside `count_words` is not the same name)."""
    code = step.code_line.strip()
    if not code.startswith("return"):
        return []

    try:
        import ast
        tree = ast.parse(code)
        ret = tree.body[0]
        if not isinstance(ret, ast.Return) or ret.value is None:
            return []
        names: List[str] = []
        for node in ast.walk(ret.value):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                if node.id not in names:
                    names.append(node.id)
        return names
    except (SyntaxError, IndexError):
        return [n for n in step.ast_reads]


def _find_critical_steps(
    timeline: ExecutionTimeline,
    lineage: List[dict],
) -> List[ExecutionStep]:
    """Find steps that actually changed result-affecting variables."""
    critical: List[ExecutionStep] = []
    lineage_vars = {item["variable"] for item in lineage}
    lineage_steps = {item["step"] for item in lineage}

    for step in timeline.steps:
        # Steps where lineage variables changed
        if any(v in lineage_vars for v in step.changed_vars):
            if step not in critical:
                critical.append(step)
        # Steps in the lineage
        if step.step_index in lineage_steps:
            if step not in critical:
                critical.append(step)

    critical.sort(key=lambda s: s.step_index)
    return critical


def _build_summary(
    result: Any,
    result_repr: str,
    lineage: List[dict],
    critical_steps: List[ExecutionStep],
    func_name: str,
    return_vars: Optional[List[str]] = None,
    recursion_depth: int = 0,
    return_code: str = "",
    none_ending: str = "",
) -> str:
    """Build a one-line plain-Chinese summary of how the result came about."""
    from reasoning.insight_summarizer import _display_prefix
    name = _display_prefix(func_name)
    if len(result_repr) > 80:
        result_repr = result_repr[:77] + "…"
    if result is None and none_ending:
        # A function without a return statement did not return None — it
        # never returned anything. `_describe_none_ending` says so and
        # reports where the variables ended up.
        return none_ending
    if recursion_depth > 1:
        if "*" in return_code:
            combine = "相乘"
        elif "+" in return_code:
            combine = "相加"
        else:
            combine = "合并"
        if recursion_depth >= 3:
            return f"{name}自己调用自己，一层层拆成 {recursion_depth} 层，再把每层的结果{combine}，最后返回 {result_repr}。"
        return f"{name}自己调用自己 {recursion_depth} 层，算出并返回 {result_repr}。"
    if not lineage:
        return f"{name}最后返回 {result_repr}。"

    # Mention the variables the return line actually hands back.
    returned = set(return_vars or [])
    primary = [l for l in lineage if l["variable"] in returned]
    others = [l for l in lineage if l["variable"] not in returned]

    primary_changes = [l for l in primary if l["event"] == "changed"]
    if primary_changes:
        last = primary_changes[-1]
        return f"{name}返回 {result_repr}，其中 {last['variable']} 到第 {last['line']} 行变成了 {last['value']}。"
    if others and any(l["event"] == "changed" for l in others):
        last = [l for l in others if l["event"] == "changed"][-1]
        return f"{name}返回 {result_repr}，关键变量 {last['variable']} 在第 {last['line']} 行变成了 {last['value']}。"
    # Nothing changed after the inputs were bound: the return line itself is
    # the computation (e.g. `return a + b`).
    if return_code:
        return f"{name}返回 {result_repr}，由 `{return_code}` 直接算出。"
    return f"{name}最后返回 {result_repr}。"


def explain_result_text(
    timeline: ExecutionTimeline,
    result: Any,
    func_name: str = "",
) -> str:
    """Produce a plain-text explanation suitable for terminal output."""
    info = explain_result(timeline, result, func_name)

    lines = []
    lines.append("=" * 60)
    lines.append("WHY THIS RESULT")
    lines.append("=" * 60)
    lines.append("")
    lines.append(f"  {info['summary']}")
    lines.append("")

    if info["lineage"]:
        lines.append("Variable Lineage:")
        for item in info["lineage"]:
            event = item["event"]
            var = item["variable"]
            val = item["value"]
            step = item["step"]
            line = item["line"]
            code = item.get("code", "")

            if event == "created":
                lines.append(f"  Step {step}: {var} = {val}  (created at line {line})")
                lines.append(f"           {code}")
            elif event == "changed":
                prev = item.get("prev_value", "?")
                lines.append(f"  Step {step}: {var}: {prev} → {val}  (line {line})")
                lines.append(f"           {code}")

    if info["critical_path"]:
        lines.append("")
        lines.append("Critical Path (steps that determined the result):")
        for cp in info["critical_path"]:
            lines.append(f"  Step {cp['step']}: {cp['code']}  ({', '.join(cp['what_changed'])})")

    lines.append("")
    lines.append(f"Total: {info['total_steps']} steps, {info['critical_steps']} critical")

    return "\n".join(lines)
