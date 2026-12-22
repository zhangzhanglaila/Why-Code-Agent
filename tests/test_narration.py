"""Golden tests for the core promise: plain-language narration and
line-accurate variable diffs.

- No step narration may show placeholder junk ("?", "?", "...", "unknown").
- Every step's post-execution state differs from its pre-execution state
  exactly on the variables listed in `changed_vars` / `new_vars` — that is
  what the replay panel renders as "什么东西变了".
"""

import os
import re
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

DEMOS = {
    "fibonacci": """def fibonacci(n=8):
    memo = {}
    a, b = 0, 1
    for i in range(n):
        memo[i] = a
        a, b = b, a + b
    return memo""",
    "factorial": """def factorial(n=5):
    if n <= 1:
        return 1
    return n * factorial(n - 1)""",
    "linked_list": """class Node:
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
    return total""",
    "filter_sort": """def process_data():
    arr = [3, 1, 4, 1, 5, 9, 2, 6]
    result = []
    for item in arr:
        if item > 3:
            result.append(item)
    sorted_result = sorted(result)
    return sum(sorted_result)""",
    "scores": """def analyze_scores(scores=[45, 82, 67, 93, 58]):
    passed = []
    total = 0
    for s in scores:
        if s >= 60:
            passed.append(s)
            total += s
    average = total / len(passed) if passed else 0
    return {"passed": passed, "average": average}""",
}

PLACEHOLDER = re.compile(r"\?|\.\.\.|…")


@pytest.fixture(scope="module")
def demo_responses():
    from api.services.analysis import build_insight_response
    out = {}
    for name, code in DEMOS.items():
        resp = build_insight_response(code, "", "python")
        assert resp.get("success"), f"{name} failed: {resp.get('error')}"
        out[name] = resp
    return out


class TestNarrationHasNoPlaceholders:
    @pytest.mark.parametrize("name", list(DEMOS))
    def test_no_placeholder_or_unknown(self, demo_responses, name):
        for step in demo_responses[name]["timeline"]:
            narration = step.get("narration") or ""
            assert step.get("event_type") != "unknown", (
                f"{name} step {step['index']} ({step['code']!r}) left as unknown"
            )
            assert not PLACEHOLDER.search(narration), (
                f"{name} step {step['index']} ({step['code']!r}) narration: {narration!r}"
            )

    def test_assignment_shows_new_value(self, demo_responses):
        steps = demo_responses["scores"]["timeline"]
        assert steps[0]["narration"] == "passed = []"
        assert steps[1]["narration"] == "total = 0"
        total_steps = [s for s in steps if s["code"].strip() == "total += s"]
        assert [s["narration"] for s in total_steps] == [
            "total += s → 82", "total += s → 149", "total += s → 242",
        ]

    def test_condition_shows_full_test_and_verdict(self, demo_responses):
        steps = [s for s in demo_responses["scores"]["timeline"]
                 if s["code"].strip() == "if s >= 60:"]
        assert steps[0]["narration"] == "判断：s >= 60 → 假"
        assert steps[1]["narration"] == "判断：s >= 60 → 真"

    def test_loop_bound_values(self, demo_responses):
        steps = [s for s in demo_responses["scores"]["timeline"]
                 if s["code"].strip() == "for s in scores:"]
        assert steps[0]["narration"] == "循环：s = 45（来自 scores）"

    def test_recursion_call_line_readable(self, demo_responses):
        steps = demo_responses["factorial"]["timeline"]
        conds = [s for s in steps if s["code"].strip() == "if n <= 1:"]
        assert conds[-1]["narration"] == "判断：n <= 1 → 真"
        assert steps[9]["narration"] == "返回 1"
        assert steps[-1]["narration"] == "返回 120"

    def test_linked_list_no_object_address(self, demo_responses):
        for step in demo_responses["linked_list"]["timeline"]:
            assert "0x" not in (step.get("narration") or "")


class TestStepStateIsPostExecution:
    def _steps(self):
        from dynamic.runtime.recorder import record_function
        from api.services.analysis import build_steps_data

        def analyze_scores(scores=[45, 82, 67, 93, 58]):
            passed = []
            total = 0
            for s in scores:
                if s >= 60:
                    passed.append(s)
                    total += s
            return {"passed": passed, "total": total}

        target = os.path.abspath(analyze_scores.__code__.co_filename)
        _, timeline = record_function(analyze_scores, target_files={target})
        return build_steps_data(timeline), timeline

    def test_changed_vars_match_value_diff(self):
        steps, _ = self._steps()
        for step in steps:
            if not step["changed"]:
                continue
            depends = step["changed"] + step["new_vars"]
            assert all(name in step["vars"] for name in depends), (
                f"step {step['index']} changed {depends} but vars lack them"
            )
        # the line that does `total += s` must already show the NEW total
        total_steps = [s for s in steps if s["code"].strip() == "total += s"]
        assert [s["vars"]["total"]["value"] for s in total_steps] == ["82", "149", "242"]

    def test_before_and_after_are_consistent(self):
        _, timeline = self._steps()
        for step in timeline.steps:
            if step.after_variables is None:
                continue
            changed = []
            for name, after in step.after_variables.items():
                before = step.variables.get(name)  # finalized = after
                prev = step.before_variables.get(name) if step.before_variables else None
                if prev is None:
                    continue
                if prev.value_repr != after.value_repr or prev.memory_id != after.memory_id:
                    changed.append(name)
            assert set(changed) == set(step.changed_vars), (
                f"step {step.step_index} ({step.code_line.strip()!r}): "
                f"values changed on {changed}, marked changed {step.changed_vars}"
            )


class TestCausalSentenceUsesFinalValue:
    def test_total_is_242(self):
        from api.services.analysis import prepare_execution, build_steps_data
        from dynamic.semantic.causal_chain import CausalChainEngine

        code = DEMOS["scores"]
        _, _, timeline, _, path = prepare_execution(code, "analyze_scores", "python")
        try:
            result = CausalChainEngine.analyze(
                build_steps_data(timeline), block_meta=timeline.block_meta,
            )
            joined = " ".join(result["causal_sentences"])
            assert "242" in joined
            assert "149" not in joined
        finally:
            if path:
                os.unlink(path)
