"""Insight Summarizer — cognitive-level function understanding.

Three layers:
1. Pattern Detection  — accumulation, mapping, selection, ordering, search, dp
2. Phase Compression  — 30 steps → 3 phases (init, iteration, return)
3. Insight Generation  — one-sentence algorithm-level explanation
"""

from __future__ import annotations
import ast
import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

from dynamic.runtime.recorder import ExecutionTimeline, ExecutionStep


# ── Pattern definitions ──────────────────────────────────────────────

# Human-readable name for each detected pattern, shown in the UI.
PATTERN_DISPLAY_NAMES: Dict[str, str] = {
    "accumulation": "累加",
    "building": "收集进容器",
    "selection": "条件筛选",
    "ordering": "先排序",
    "memoization": "记忆表",
    "search": "找到就停",
    "swap": "两值交换",
    "transformation": "变换序列",
}

@dataclass
class Pattern:
    name: str
    confidence: float
    evidence: List[str]
    description: str
    # Step span where the pattern was observed (indices into timeline.steps).
    start_step: int = 0
    end_step: int = 0
    key_steps: List[int] = field(default_factory=list)

    def to_detected(self) -> Dict[str, Any]:
        """Shape consumed by the UI's pattern chips (`detected_patterns`)."""
        return {
            "pattern_name": self.name,
            "display_name": PATTERN_DISPLAY_NAMES.get(self.name, self.name),
            "description": self.description,
            "start_step": self.start_step,
            "end_step": self.end_step,
            "confidence": self.confidence,
            "key_steps": list(self.key_steps),
            "evidence": list(self.evidence),
        }


@dataclass
class Phase:
    name: str
    start_step: int
    end_step: int
    description: str
    key_variables: List[str]
    step_count: int


@dataclass
class Insight:
    one_liner: str
    algorithm_type: str
    patterns: List[Pattern]
    phases: List[Phase]
    explanation_levels: Dict[str, str]  # level1/level2/level3
    confidence: float


# ── Pattern detectors ────────────────────────────────────────────────

def _detect_patterns(timeline: ExecutionTimeline, result: Any) -> List[Pattern]:
    """Detect algorithmic patterns from execution timeline."""
    patterns: List[Pattern] = []
    steps = timeline.steps

    # Step spans observed per pattern name (filled as detectors fire).
    observed: Dict[str, List[int]] = {}

    # Build variable change profiles
    var_changes: Dict[str, List[Tuple[int, str]]] = {}
    var_types: Dict[str, str] = {}
    for step in steps:
        for name in step.changed_vars:
            if name not in var_changes:
                var_changes[name] = []
            snap = step.variables.get(name)
            if snap:
                var_changes[name].append((step.step_index, snap.value_repr))
                var_types[name] = snap.value_type

    # 1. Accumulation pattern: a NUMBER repeatedly grows because the loop keeps
    # adding into it. A loop header-variable (e.g. `item` in `for item in arr`)
    # just takes each element in turn, and a tuple swap (`a, b = b, a + b`)
    # moves old values around — neither is an accumulator.
    loop_targets: Set[str] = set()
    for step in steps:
        code = step.code_line.strip()
        if code.startswith("for "):
            loop_targets.update(_for_targets(code))

    def _is_accumulator(var: str, changes: List[Tuple[int, str]]) -> bool:
        if var in loop_targets:
            return False
        if _is_swap_var(var, changes, timeline):
            return False
        # The variable must be written from itself: `total += s`,
        # `total = total + s`, `best = max(best, x)`. A plain re-assignment
        # like `a = b` in a swap does not count.
        self_ref_writes = 0
        for step_idx, _ in changes:
            step = timeline.get_step(step_idx)
            if step is None:
                continue
            code = step.code_line.strip()
            if var in step.ast_writes and var in step.ast_reads:
                self_ref_writes += 1
            elif re.search(rf"\b{re.escape(var)}\s*(\+=|-=|\*=|//=|/=|%=)", code):
                self_ref_writes += 1
        return self_ref_writes >= 1

    for var, changes in var_changes.items():
        if var_types.get(var) not in ("int", "float"):
            continue
        if len(changes) >= 3 and _is_accumulator(var, changes):
            values = [v for _, v in changes]
            if _is_growing(values):
                idx = [i for i, _ in changes]
                observed["accumulation"] = idx
                patterns.append(Pattern(
                    name="accumulation",
                    confidence=0.9,
                    evidence=[f"{var} 从 {values[0]} 一路变成 {values[-1]}（共更新 {len(values)} 次）"],
                    description=f"{var} 在循环里不断累加：{values[0]} → {values[-1]}",
                    start_step=min(idx), end_step=max(idx),
                ))

    # 2. Dict/List building pattern: container grows via append/update
    for step in steps:
        code = step.code_line.strip()
        for var in step.changed_vars:
            snap = step.variables.get(var)
            if snap and snap.value_type in ("dict", "list", "set"):
                if ".append(" in code or ".add(" in code or "[" in code and "] =" in code:
                    b_steps = observed.get("building", [])
                    b_steps.append(step.step_index)
                    observed["building"] = b_steps
                    if not any(p.name == "building" and var in p.description for p in patterns):
                        patterns.append(Pattern(
                            name="building",
                            confidence=0.85,
                            evidence=[f"第 {step.step_index} 步真的改了 {var}：{code}"],
                            description=f"通过追加/赋值，一步步把 {var} 装满",
                            start_step=step.step_index,
                            end_step=step.step_index,
                        ))
                    break

    # 3. Selection/filtering pattern: if-guard in loop
    loop_vars = set()
    filter_evidence = []
    filter_steps: List[int] = []
    for step in steps:
        code = step.code_line.strip()
        if code.startswith("for ") or code.startswith("while "):
            for name in step.variables:
                loop_vars.add(name)
        if code.startswith("if ") and loop_vars:
            filter_evidence.append(f"第 {step.step_index} 步：{code}")
            filter_steps.append(step.step_index)

    if filter_evidence and len(filter_evidence) >= 2:
        observed["selection"] = filter_steps
        patterns.append(Pattern(
            name="selection",
            confidence=0.8,
            evidence=filter_evidence[:3],
            description="循环里按条件筛选，只有满足条件的才处理",
            start_step=min(filter_steps), end_step=max(filter_steps),
        ))

    # 4. Sorting pattern
    for step in steps:
        code = step.code_line.strip()
        if "sorted(" in code or ".sort(" in code:
            observed.setdefault("ordering", []).append(step.step_index)
            if not any(p.name == "ordering" for p in patterns):
                patterns.append(Pattern(
                    name="ordering",
                    confidence=0.95,
                    evidence=[f"第 {step.step_index} 步：{code}"],
                    description="用之前先把数据排好序",
                    start_step=step.step_index, end_step=step.step_index,
                ))

    # 5. DP/memoization pattern: dict used as cache
    for step in steps:
        code = step.code_line.strip()
        for var_name, snap in step.variables.items():
            if snap.value_type == "dict" and ("memo" in var_name.lower() or "cache" in var_name.lower()):
                observed.setdefault("memoization", []).append(step.step_index)
                if not any(p.name == "memoization" for p in patterns):
                    patterns.append(Pattern(
                        name="memoization",
                        confidence=0.9,
                        evidence=[f"第 {step.step_index} 步出现缓存表 {var_name}"],
                        description=f"把算过的结果记进 {var_name}，下次直接查",
                        start_step=step.step_index, end_step=step.step_index,
                    ))
                break

    # 6. Search pattern: looking for specific value
    for step in steps:
        code = step.code_line.strip()
        if "break" in code and step.changed_vars:
            observed.setdefault("search", []).append(step.step_index)
            if not any(p.name == "search" for p in patterns):
                patterns.append(Pattern(
                    name="search",
                    confidence=0.7,
                    evidence=[f"第 {step.step_index} 步提前收工：{code}"],
                    description="找到就停，不再往下找",
                    start_step=step.step_index, end_step=step.step_index,
                ))

    # 7. Swap pattern: a, b = b, a
    for step in steps:
        code = step.code_line.strip()
        if re.match(r"\w+,\s*\w+\s*=\s*\w+,\s*\w+", code):
            observed.setdefault("swap", []).append(step.step_index)
            if not any(p.name == "swap" for p in patterns):
                patterns.append(Pattern(
                    name="swap",
                    confidence=0.85,
                    evidence=[f"第 {step.step_index} 步：{code}"],
                    description="把两个变量的值对调",
                    start_step=step.step_index, end_step=step.step_index,
                ))

    # 8. Mapping pattern: transform input → output
    for step in steps:
        code = step.code_line.strip()
        for func in ("map(", "lambda", "comprehension"):
            if func in code:
                observed.setdefault("transformation", []).append(step.step_index)
                if not any(p.name == "transformation" for p in patterns):
                    patterns.append(Pattern(
                        name="transformation",
                        confidence=0.75,
                        evidence=[f"第 {step.step_index} 步：{code}"],
                        description="把一个序列变换成另一个",
                        start_step=step.step_index, end_step=step.step_index,
                    ))
                break

    # Deduplicate by name, keep highest confidence, and attach the observed
    # step span (start/end + up to 5 representative steps).
    seen: Dict[str, Pattern] = {}
    for p in patterns:
        if p.name not in seen or p.confidence > seen[p.name].confidence:
            seen[p.name] = p
    for name, p in seen.items():
        idx = sorted(set(observed.get(name) or []))
        if idx:
            p.start_step = idx[0]
            p.end_step = idx[-1]
            p.key_steps = _sample_steps(idx, 5)
        else:
            p.start_step = p.end_step = 0
    return list(seen.values())


def _sample_steps(steps: List[int], limit: int) -> List[int]:
    """At most `limit` representative steps, keeping the first and last."""
    if len(steps) <= limit:
        return steps
    if limit <= 2:
        return steps[:limit]
    middle = steps[1:-1]
    count = limit - 2
    picked = [middle[int(i * (len(middle) - 1) / max(1, count - 1))] for i in range(count)]
    return sorted(set([steps[0]] + picked + [steps[-1]]))


def _for_targets(code: str) -> List[str]:
    """Variable names bound by a `for ... in ...:` header."""
    m = re.match(r"for\s+(.+?)\s+in\b", code)
    if not m:
        return []
    return re.findall(r"[A-Za-z_]\w*", m.group(1))


def _is_swap_var(
    var: str,
    changes: List[Tuple[int, str]],
    timeline: ExecutionTimeline,
) -> bool:
    """True when every change of `var` came from a tuple swap/unpack such as
    `a, b = b, a + b` — the value moves between two variables, nothing is
    accumulated into `var`."""
    if not changes:
        return False
    saw_tuple = False
    for step_idx, _ in changes:
        step = timeline.get_step(step_idx)
        if step is None:
            return False
        code = step.code_line.strip()
        m = re.match(r"([A-Za-z_]\w*(?:\s*,\s*[A-Za-z_]\w*)+)\s*=", code)
        if not m:
            return False
        lhs = [n.strip() for n in m.group(1).split(",")]
        if var not in lhs:
            return False
        saw_tuple = True
    return saw_tuple


def _is_growing(values: List[str]) -> bool:
    """Check if a sequence of repr values shows growth."""
    try:
        nums = []
        for v in values:
            cleaned = v.strip("[](){}").split(",")[0].strip()
            nums.append(float(cleaned))
        return len(nums) >= 2 and nums[-1] > nums[0]
    except (ValueError, IndexError):
        # Check dict growth
        if all(v.startswith("{") for v in values):
            return len(values[-1]) > len(values[0])
        # Check list growth
        if all(v.startswith("[") for v in values):
            return len(values[-1]) > len(values[0])
        return False


# ── Phase compression ────────────────────────────────────────────────

def _compress_phases(timeline: ExecutionTimeline) -> List[Phase]:
    """Compress N steps into 3-5 semantic phases."""
    steps = timeline.steps
    if not steps:
        return []

    phases: List[Phase] = []
    current_phase_start = 0
    current_phase_type = "init"

    # Classify each step
    step_types = []
    for step in steps:
        code = step.code_line.strip()
        if not code or code.startswith("#"):
            step_types.append("empty")
        elif any(code.startswith(k) for k in ("def ", "class ", "import ", "from ")):
            step_types.append("definition")
        elif any(code.startswith(k) for k in ("for ", "while ")):
            step_types.append("loop_header")
        elif code.startswith("if ") or code.startswith("elif "):
            step_types.append("condition")
        elif code.startswith("return "):
            step_types.append("return")
        elif step.new_vars and not step.changed_vars:
            step_types.append("init")
        elif step.changed_vars:
            step_types.append("mutation")
        else:
            step_types.append("other")

    # Phase boundaries: transitions between major phases
    for i, stype in enumerate(step_types):
        # Transition: init → iteration
        if stype == "loop_header" and current_phase_type == "init":
            phases.append(Phase(
                name="Initialization",
                start_step=current_phase_start,
                end_step=i - 1,
                description="Set up initial state and variables",
                key_variables=_get_phase_vars(steps[current_phase_start:i]),
                step_count=i - current_phase_start,
            ))
            current_phase_start = i
            current_phase_type = "iteration"

        # Transition: iteration → post-processing
        elif stype == "return" and current_phase_type == "iteration":
            phases.append(Phase(
                name="Iteration",
                start_step=current_phase_start,
                end_step=i - 1,
                description="Main computation loop",
                key_variables=_get_phase_vars(steps[current_phase_start:i]),
                step_count=i - current_phase_start,
            ))
            current_phase_start = i
            current_phase_type = "finalize"

        # Transition: init → finalize (no loop)
        elif stype == "return" and current_phase_type == "init":
            phases.append(Phase(
                name="Computation",
                start_step=current_phase_start,
                end_step=i - 1,
                description="Direct computation without iteration",
                key_variables=_get_phase_vars(steps[current_phase_start:i]),
                step_count=i - current_phase_start,
            ))
            current_phase_start = i
            current_phase_type = "finalize"

    # Last phase
    if current_phase_start < len(steps):
        name = {
            "init": "Computation",
            "iteration": "Iteration (continued)",
            "finalize": "Return",
        }.get(current_phase_type, "Finalization")

        phases.append(Phase(
            name=name,
            start_step=current_phase_start,
            end_step=len(steps) - 1,
            description=_describe_final_phase(steps[current_phase_start:]),
            key_variables=_get_phase_vars(steps[current_phase_start:]),
            step_count=len(steps) - current_phase_start,
        ))

    # If no phases detected, create a single phase
    if not phases:
        phases.append(Phase(
            name="Execution",
            start_step=0,
            end_step=len(steps) - 1,
            description="Single-pass execution",
            key_variables=_get_phase_vars(steps),
            step_count=len(steps),
        ))

    return phases


def _get_phase_vars(steps: List[ExecutionStep]) -> List[str]:
    """Get the most important variables in a phase."""
    var_importance: Dict[str, int] = {}
    for step in steps:
        for name in step.changed_vars:
            var_importance[name] = var_importance.get(name, 0) + 2
        for name in step.new_vars:
            var_importance[name] = var_importance.get(name, 0) + 3
    sorted_vars = sorted(var_importance.items(), key=lambda x: -x[1])
    return [name for name, _ in sorted_vars[:5]]


def _describe_final_phase(steps: List[ExecutionStep]) -> str:
    for step in steps:
        code = step.code_line.strip()
        if code.startswith("return "):
            return f"Return result: {code}"
    return "Finalization"


# ── Insight generation ───────────────────────────────────────────────

def _short_repr(value: Any, limit: int = 60) -> str:
    text = repr(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"


_SCRIPT_ENTRY_NAMES = {"", "__main__", "<module>"}


def _is_script_entry(func_name: str) -> bool:
    """Top-level script code is wrapped in a synthetic `__main__()`; that
    name is an implementation detail, never something to show a learner."""
    return not func_name or func_name in _SCRIPT_ENTRY_NAMES


def _display_prefix(func_name: str) -> str:
    """Subject of a sentence: `total() ` for named functions (trailing space
    so `f() 把数据算完` reads naturally) or `这段代码` for scripts."""
    if _is_script_entry(func_name):
        return "这段代码"
    return f"{func_name}() "


def _entry_call_id(timeline: ExecutionTimeline) -> Optional[int]:
    """call_id of the frame the user asked about (the outermost call)."""
    for evt in getattr(timeline, "call_events", None) or []:
        if evt.parent_call_id is None:
            return evt.call_id
    return None


def _entry_steps(timeline: ExecutionTimeline) -> List[ExecutionStep]:
    cid = _entry_call_id(timeline)
    if cid is None:
        return list(timeline.steps)
    scoped = [s for s in timeline.steps if s.call_id == cid]
    return scoped or list(timeline.steps)


def _return_state(timeline: ExecutionTimeline, result: Any) -> str:
    """How the entry frame handed control back to its caller.

    - 'value': returned something (not None)
    - 'explicit_none': ran a `return` / `return None` statement
    - 'implicit_none': fell off the end without a return statement
    - 'unknown_none': inline `if ...: return None` — can't tell if taken
    """
    if result is not None:
        return "value"
    steps = _entry_steps(timeline)
    if not steps:
        return "implicit_none"
    last = max(steps, key=lambda s: s.step_index)
    code = (last.code_line or "").strip()
    try:
        stmt = ast.parse(code).body[0]
    except Exception:
        return "explicit_none" if code.startswith("return") else "implicit_none"
    if isinstance(stmt, ast.Return):
        return "explicit_none"
    if isinstance(stmt, (ast.If, ast.While, ast.For)) and any(
        isinstance(node, ast.Return) for node in ast.walk(stmt)
    ):
        return "unknown_none"
    return "implicit_none"


def _final_state_note(timeline: ExecutionTimeline, limit: int = 3) -> str:
    """`结束时 x = 1、y = 2` — where the variables ended up. Used when the
    code never returned anything, so the final state IS the outcome."""
    steps = _entry_steps(timeline)
    if not steps:
        return ""
    last = max(steps, key=lambda s: s.step_index)
    state = last.state_after or {}
    parts: List[str] = []
    for name, snap in state.items():
        if name.startswith("_") or name in ("self", "cls"):
            continue
        text = getattr(snap, "value_repr", None)
        if text is None:
            continue
        text = str(text)
        if len(text) > 40:
            text = text[:39] + "…"
        parts.append(f"{name} = {text}")
        if len(parts) >= limit:
            break
    return "结束时 " + "、".join(parts) if parts else ""


def _describe_none_ending(
    timeline: ExecutionTimeline, result: Any, func_name: str
) -> str:
    """A full sentence for a run whose result is None.

    `f() 最后返回 None` is wrong for a function without any `return` — it
    did not return None, it never returned anything. Say that instead, and
    tell the learner where the variables ended up."""
    name = _display_prefix(func_name)
    note = _final_state_note(timeline)
    tail = f"，{note}" if note else ""
    state = _return_state(timeline, result)
    if _is_script_entry(func_name):
        return f"{name}跑完后没有返回值{tail}。"
    if state == "implicit_none":
        return f"{name}里没有写 return，算完后没有返回值{tail}。"
    return f"{name}最后返回 None{tail}。"


def _data_sources(timeline: ExecutionTimeline) -> List[str]:
    """Parameters the call was made with — where the data comes from.

    Loop variables and variables built by the function itself are not
    sources; with no parameters, the first non-loop variable is used."""
    sources: List[str] = []
    for name in (timeline.call_args or {}):
        if name not in ("self", "cls"):
            sources.append(name)
    return sources[:3]


def _pattern_ending(
    timeline: ExecutionTimeline, result: Any, func_name: str
) -> str:
    """Closing clause for a pattern sentence (`…，最后返回 6。`)."""
    if result is not None:
        return f"最后返回 {_short_repr(result, 80)}。"
    note = _final_state_note(timeline)
    tail = f"；{note}" if note else ""
    if _is_script_entry(func_name):
        return f"{note}。" if note else "跑完后没有返回值。"
    if _return_state(timeline, result) == "implicit_none":
        return f"但没有写 return，算完后没有返回值{tail}。"
    return f"最后返回 None{tail}。"


def _generate_insight(
    timeline: ExecutionTimeline,
    result: Any,
    func_name: str,
    patterns: List[Pattern],
    phases: List[Phase],
) -> str:
    """Generate a one-sentence plain-Chinese summary of what the run did."""
    result_repr = _short_repr(result, 80)
    name = _display_prefix(func_name)
    sources = _data_sources(timeline)
    source_text = "、".join(sources) if sources else "手里的数据"
    src = f" {source_text} " if sources else "数据"

    pattern_names = {p.name: p for p in patterns}
    ending = _pattern_ending(timeline, result, func_name)

    if "memoization" in pattern_names and "building" in pattern_names:
        return f"{name}把算过的结果存进表里反复使用，{ending}"
    if "accumulation" in pattern_names and "selection" in pattern_names:
        acc_var = ""
        for p in patterns:
            if p.name == "accumulation" and p.evidence:
                acc_var = p.evidence[0].split(" ", 1)[0]
                break
        return (
            f"{name}把{src}逐个过一遍：满足条件的挑出来，同时累加进 {acc_var or '结果'}，"
            f"{ending}"
        )
    if "accumulation" in pattern_names:
        return f"{name}把{src}一个个累加起来，{ending}"
    if "building" in pattern_names and "selection" in pattern_names:
        return f"{name}从{src}里挑出符合条件的，收集成一个新结果，{ending}"
    if "building" in pattern_names:
        return f"{name}一步步把结果搭出来，{ending}"
    if "ordering" in pattern_names:
        return f"{name}对{src}排序整理，{ending}"
    if "search" in pattern_names:
        return f"{name}在{src}里查找，找到就停，{ending}"
    if "transformation" in pattern_names:
        return f"{name}把{src}变换成新的形式，{ending}"
    if isinstance(result, (dict, list, tuple)) and result:
        kind = {"dict": "字典", "list": "列表", "tuple": "元组"}[type(result).__name__]
        return f"{name}处理完{src}后，得到一个{kind}：{result_repr}。"
    if result is None:
        return _describe_none_ending(timeline, result, func_name)
    if type(result) is bool or isinstance(result, (int, float, str)):
        result_desc = result_repr
    else:
        result_desc = result_repr
    return f"{name}把{src}算完后，得到 {result_desc}。"


def _generate_level_explanations(
    timeline: ExecutionTimeline,
    result: Any,
    func_name: str,
    patterns: List[Pattern],
    phases: List[Phase],
) -> Dict[str, str]:
    """Generate three levels of explanation."""
    result_repr = repr(result)
    if len(result_repr) > 100:
        result_repr = result_repr[:97] + "..."

    # Level 1: Step-by-step (what happened)
    level1_lines = []
    for step in timeline.steps:
        code = step.code_line.strip()
        if not code:
            continue
        change_info = ""
        if step.changed_vars:
            change_info = f"  [{', '.join(step.changed_vars)} changed]"
        level1_lines.append(f"  Step {step.step_index}: {code}{change_info}")
    level1 = f"Execution trace ({len(timeline.steps)} steps):\n" + "\n".join(level1_lines[:20])
    if len(level1_lines) > 20:
        level1 += f"\n  ... ({len(level1_lines) - 20} more steps)"

    # Level 2: Pattern-level (how it works)
    level2_lines = []
    for phase in phases:
        vars_str = ", ".join(phase.key_variables[:3]) if phase.key_variables else ""
        level2_lines.append(f"  Phase: {phase.name} ({phase.step_count} steps)")
        level2_lines.append(f"    {phase.description}")
        if vars_str:
            level2_lines.append(f"    Key variables: {vars_str}")
    level2_lines.append("")
    for p in patterns:
        level2_lines.append(f"  Pattern: {p.name} (confidence {p.confidence:.0%})")
        level2_lines.append(f"    {p.description}")
        if p.evidence:
            level2_lines.append(f"    Evidence: {p.evidence[0]}")
    level2 = f"Algorithm structure ({len(phases)} phases, {len(patterns)} patterns):\n" + "\n".join(level2_lines)

    # Level 3: Cognitive insight (why it works)
    insight = _abnormal_one_liner(timeline, func_name) or _generate_insight(
        timeline, result, func_name, patterns, phases
    )
    level3 = f"Insight: {insight}"

    return {
        "level1_trace": level1,
        "level2_pattern": level2,
        "level3_insight": level3,
    }


# ── Public API ───────────────────────────────────────────────────────

def _abnormal_one_liner(timeline: ExecutionTimeline, func_name: str) -> Optional[str]:
    """Plain-language headline for a run that raised or was cut off.

    Returns None for normal runs."""
    name = _display_prefix(func_name)
    error = getattr(timeline, "error", None)
    if error:
        where = f"第 {error.get('line')} 行" if error.get("line") else "某一行"
        msg = error.get("message") or ""
        detail = f"{error.get('type', '错误')}" + (f": {msg}" if msg else "")
        return f"{name}在{where}出错了 —— {detail}。"
    if getattr(timeline, "limit_reason", None):
        kind = "跑得太久" if timeline.limit_reason == "time" else "步数太多"
        return f"{name}{kind}还没结束，被叫停了（可能是循环停不下来）。"
    return None


def summarize_insight(
    timeline: ExecutionTimeline,
    result: Any,
    func_name: str = "",
) -> Insight:
    """Produce cognitive-level insight from execution timeline."""
    patterns = _detect_patterns(timeline, result)
    phases = _compress_phases(timeline)
    abnormal = _abnormal_one_liner(timeline, func_name)
    one_liner = abnormal or _generate_insight(timeline, result, func_name, patterns, phases)
    levels = _generate_level_explanations(timeline, result, func_name, patterns, phases)

    # Determine algorithm type
    algo_type = "general"
    pattern_names = {p.name for p in patterns}
    if getattr(timeline, "error", None):
        algo_type = "error"
    elif getattr(timeline, "limit_reason", None):
        algo_type = "interrupted"
    elif "memoization" in pattern_names:
        algo_type = "dynamic_programming"
    elif "accumulation" in pattern_names and "selection" in pattern_names:
        algo_type = "filter_accumulate"
    elif "accumulation" in pattern_names:
        algo_type = "accumulate"
    elif "building" in pattern_names:
        algo_type = "construction"
    elif "search" in pattern_names:
        algo_type = "search"
    elif "ordering" in pattern_names:
        algo_type = "sort_transform"

    # Confidence from pattern strengths
    if patterns:
        confidence = max(p.confidence for p in patterns)
    else:
        confidence = 0.5

    return Insight(
        one_liner=one_liner,
        algorithm_type=algo_type,
        patterns=patterns,
        phases=phases,
        explanation_levels=levels,
        confidence=confidence,
    )


def insight_text(insight: Insight) -> str:
    """Format insight as human-readable text."""
    lines = []
    lines.append("=" * 60)
    lines.append("INSIGHT")
    lines.append("=" * 60)
    lines.append("")
    lines.append(f"  {insight.one_liner}")
    lines.append("")
    lines.append(f"  Algorithm type: {insight.algorithm_type}")
    lines.append(f"  Confidence: {insight.confidence:.0%}")
    lines.append("")

    if insight.phases:
        lines.append("Phases:")
        for p in insight.phases:
            lines.append(f"  {p.name} (steps {p.start_step}-{p.end_step}, {p.step_count} steps)")
            lines.append(f"    {p.description}")
        lines.append("")

    if insight.patterns:
        lines.append("Patterns detected:")
        for p in insight.patterns:
            lines.append(f"  [{p.name}] {p.description} ({p.confidence:.0%})")
        lines.append("")

    # Level 3 insight
    lines.append(insight.explanation_levels.get("level3_insight", ""))

    return "\n".join(lines)
