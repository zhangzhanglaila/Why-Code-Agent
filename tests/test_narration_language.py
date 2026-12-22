"""Narration for real-world Python: exceptions on a line, attribute changes,
comprehensions, method calls with receivers, nested unpacking, lambda-free
helpers — none of these may turn a step into "unknown" or hide what changed."""

import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PLACEHOLDER = re.compile(r"\?|\.\.\.|…")


def _steps(code, func_name=""):
    from api.services.analysis import build_insight_response
    r = build_insight_response(code, func_name, "python")
    assert r.get("success"), r.get("error")
    return r


class TestExceptionNarration:
    def test_caught_exception_line_is_narrated_as_error(self):
        code = (
            "def safe_div(a=10, b=0):\n"
            "    try:\n"
            "        return a / b\n"
            "    except ZeroDivisionError:\n"
            "        return None\n"
        )
        r = _steps(code, "safe_div")
        raised = [s for s in r["timeline"] if s["code"].strip() == "return a / b"]
        assert len(raised) == 1
        assert raised[0]["event_type"] == "raise"
        assert "ZeroDivisionError" in raised[0]["narration"]
        # The continue-to-except line is still narrated.
        exc_line = [s for s in r["timeline"] if s["code"].strip().startswith("except")]
        assert exc_line and "ZeroDivisionError" in exc_line[0]["narration"]

    def test_uncaught_raise_still_narrated(self):
        code = "def boom(x=1):\n    y = x + 1\n    raise ValueError('bad')\n"
        r = _steps(code, "boom")
        last = r["timeline"][-1]
        assert "ValueError" in last["narration"]


class TestAttributeNarration:
    def test_self_attr_augassign_shows_before_and_after(self):
        code = (
            "class Counter:\n"
            "    def __init__(self):\n"
            "        self.count = 0\n\n"
            "    def add(self, x):\n"
            "        self.count += x\n"
            "        return self.count\n"
        )
        r = _steps(code, "Counter.add")
        step = r["timeline"][0]
        assert step["code"].strip() == "self.count += x"
        assert "self.count" in step["narration"]
        assert "0" in step["narration"] and "5" in step["narration"]
        assert step["attr_changes"] == [{
            "var": "self", "attr": "count", "path": "self.count", "old": "0", "new": "5",
        }]

    def test_pointer_attr_assignment_reports_change(self):
        code = (
            "class Node:\n"
            "    def __init__(self, val):\n"
            "        self.val = val\n"
            "        self.next = None\n\n"
            "def link():\n"
            "    a = Node(1)\n"
            "    b = Node(2)\n"
            "    a.next = b\n"
            "    return a.next.val\n"
        )
        r = _steps(code, "link")
        link_step = [s for s in r["timeline"] if s["code"].strip() == "a.next = b"]
        assert link_step, "link step missing"
        assert link_step[0]["attr_changes"][0]["path"] == "a.next"
        assert link_step[0]["attr_changes"][0]["old"] == "None"
        assert "a.next" in link_step[0]["narration"]


class TestComprehensions:
    def test_list_comprehension_is_one_step_with_real_result(self):
        code = "def squares(n=4):\n    return [i * i for i in range(n) if i % 2 == 0]\n"
        r = _steps(code, "squares")
        assert len(r["timeline"]) == 1
        step = r["timeline"][0]
        assert step["narration"] == "返回 [0, 4]"
        assert not any(".0" in (s.get("code") or "") for s in r["timeline"])
        # The synthetic comprehension frame never leaks a variable named `.0`
        assert all(".0" not in s["vars"] for s in r["timeline"])

    def test_dict_comprehension_is_one_step(self):
        code = "def lengths(words=['a', 'bb']):\n    return {w: len(w) for w in words}\n"
        r = _steps(code, "lengths")
        assert len(r["timeline"]) == 1
        assert r["timeline"][0]["narration"] == "返回 {'a': 1, 'bb': 2}"

    def test_comprehension_source_shows_filter(self):
        from dynamic.semantic.narrator import SemanticNarrator
        n = SemanticNarrator("x = [i for i in range(3) if i > 1]\n")
        ev = n.analyze_step("x = [i for i in range(3) if i > 1]", {})
        assert "if i > 1" in ev.narration


class TestMethodAndLoopNarration:
    def test_method_calls_keep_their_receiver(self):
        # When the result is known, the narration shows the value...
        code = "def clean(text='  Hi There  '):\n    return '-'.join(text.strip().lower().split())\n"
        r = _steps(code, "clean")
        assert r["timeline"][0]["narration"] == "返回 'hi-there'"
        # ...and when the value is unknown, the source keeps the receiver.
        from dynamic.semantic.narrator import SemanticNarrator
        n = SemanticNarrator("class S:\n    def go(self, text):\n        return text.strip()\n")
        ev = n.analyze_step("return text.strip()", {})
        assert ev.narration == "返回 text.strip()"

    def test_method_call_in_expression_keeps_receiver(self):
        from dynamic.semantic.narrator import SemanticNarrator
        n = SemanticNarrator("x = counts.get(w)\n")
        ev = n.analyze_step("x = counts.get(w)", {})
        assert "counts.get(w)" in ev.narration

    def test_dict_update_shows_get_receiver(self):
        code = (
            "def count_words(words=['a', 'b', 'a']):\n"
            "    counts = {}\n"
            "    for w in words:\n"
            "        counts[w] = counts.get(w, 0) + 1\n"
            "    return counts\n"
        )
        r = _steps(code, "count_words")
        assert any("counts.get(w, 0)" in s["narration"] for s in r["timeline"])

    def test_nested_unpacking_in_for_loop(self):
        code = (
            "def merge(a=[1, 3], b=[2, 4]):\n"
            "    out = []\n"
            "    for i, (x, y) in enumerate(zip(a, b)):\n"
            "        out.append(x + y)\n"
            "    return out\n"
        )
        r = _steps(code, "merge")
        loop_steps = [s for s in r["timeline"] if s["code"].strip().startswith("for ")]
        assert loop_steps
        for s in loop_steps:
            assert "?" not in s["narration"], s["narration"]
            assert "x" in s["narration"] and "y" in s["narration"]
            assert "?" not in s["narration"].replace("？", "")

    def test_set_add_is_a_known_operation(self):
        code = (
            "def has_dup(nums=[1, 2, 2]):\n"
            "    seen = set()\n"
            "    for n in nums:\n"
            "        if n in seen:\n"
            "            return True\n"
            "        seen.add(n)\n"
            "    return False\n"
        )
        r = _steps(code, "has_dup")
        adds = [s for s in r["timeline"] if s["code"].strip() == "seen.add(n)"]
        assert adds
        for s in adds:
            assert s["event_type"] == "list_op"
            assert "seen" in s["narration"] and "{" in s["narration"]


class TestOneLineStatements:
    def test_inline_if_return_says_it_returned(self):
        code = "def test(x=5):\n    if x > 3: return \"big\"\n    return \"small\"\n"
        r = _steps(code, "test")
        first = r["timeline"][0]
        assert first["code"].strip() == 'if x > 3: return "big"'
        assert "big" in first["narration"]
        assert "返回" in first["narration"]

    def test_inline_if_not_taken_says_body_did_not_run(self):
        code = "def test(x=1):\n    if x > 3: return \"big\"\n    return \"small\"\n"
        r = _steps(code, "test")
        first = r["timeline"][0]
        assert "big" not in first["narration"] or "没执行" in first["narration"]
        assert "没执行" in first["narration"]
        assert r["timeline"][-1]["narration"] == "返回 'small'"

    def test_inline_while_reports_passes_and_final_value(self):
        code = "def loop(n=3):\n    i = 0\n    while i < n: i += 1\n    return i\n"
        r = _steps(code, "loop")
        step = [s for s in r["timeline"] if s["code"].strip().startswith("while ")][0]
        assert "3 次" in step["narration"]
        assert "从 0 变成 3" in step["narration"]
        assert step["changed"] == ["i"]
        assert step["vars"]["i"]["value"] == "3"

    def test_inline_while_zero_iterations(self):
        code = "def loop(n=0):\n    i = 3\n    while i < n: i += 1\n    return i\n"
        r = _steps(code, "loop")
        step = [s for s in r["timeline"] if s["code"].strip().startswith("while ")][0]
        assert "一次都没执行" in step["narration"]
        assert step["changed"] == []

    def test_inline_for_accumulates(self):
        code = "def loop2(n=3):\n    s = 0\n    for i in range(n): s += i\n    return s\n"
        r = _steps(code, "loop2")
        step = [s for s in r["timeline"] if s["code"].strip().startswith("for ")][0]
        assert "3 次" in step["narration"]
        assert "从 0 变成 3" in step["narration"]
        assert step["changed"] == ["s"]
        assert step["new_vars"] == ["i"]
        assert step["vars"]["s"]["value"] == "3"

    def test_inline_for_zero_iterations(self):
        code = "def loop2(n=0):\n    s = 0\n    for i in range(n): s += i\n    return s\n"
        r = _steps(code, "loop2")
        step = [s for s in r["timeline"] if s["code"].strip().startswith("for ")][0]
        assert "一次都没执行" in step["narration"]

    def test_inline_if_assignment_shows_before_after(self):
        code = "def f(x=5):\n    result = 0\n    if x > 3: result = 10\n    return result\n"
        r = _steps(code, "f")
        step = [s for s in r["timeline"] if s["code"].strip().startswith("if ")][0]
        assert "从 0 变成 10" in step["narration"]
        assert step["changed"] == ["result"]

    def test_inline_if_assignment_false(self):
        code = "def f(x=1):\n    result = 0\n    if x > 3: result = 10\n    return result\n"
        r = _steps(code, "f")
        step = [s for s in r["timeline"] if s["code"].strip().startswith("if ")][0]
        assert "没执行" in step["narration"]
        assert step["changed"] == []

    def test_inline_elif_return(self):
        code = (
            "def grade(score=75):\n"
            "    if score >= 90:\n"
            "        return \"A\"\n"
            "    elif score >= 60: return \"pass\"\n"
            "    else: return \"fail\"\n"
        )
        r = _steps(code, "grade")
        step = [s for s in r["timeline"] if s["code"].strip().startswith("elif")][0]
        assert step["event_type"] != "unknown"
        assert "pass" in step["narration"] and "返回" in step["narration"]

    def test_inline_else_return(self):
        code = "def g(x=1):\n    if x > 3: return \"big\"\n    else: return \"small\"\n"
        r = _steps(code, "g")
        step = [s for s in r["timeline"] if s["code"].strip().startswith("else")][0]
        assert "small" in step["narration"] and "返回" in step["narration"]
        assert "True" not in step["narration"]


class TestNoRegressions:
    def test_factorial_still_readable(self):
        code = "def factorial(n=5):\n    if n <= 1:\n        return 1\n    return n * factorial(n - 1)\n"
        r = _steps(code, "factorial")
        assert r["timeline"][-1]["narration"] == "返回 120"
        assert all(not PLACEHOLDER.search(s["narration"]) for s in r["timeline"])


class TestCallNarration:
    """A call to another function is delegation, not recursion. Only the
    function currently running calling itself is `递归调用`."""

    def test_helper_call_is_not_labelled_recursive(self):
        code = (
            "def double(x):\n"
            "    return x * 2\n\n"
            "def caller(x=3):\n"
            "    y = double(x)\n"
            "    return y\n"
        )
        r = _steps(code, "caller")
        call_step = [s for s in r["timeline"] if s["code"].strip() == "y = double(x)"][0]
        assert call_step["event_type"] == "function_call"
        assert call_step["narration"] == "调用 double(x) → 6"
        assert "递归" not in call_step["narration"]
        assert "recursion" not in (call_step.get("semantic_tags") or [])

    def test_top_level_script_call_to_helper_is_not_recursive(self):
        code = "def foo(x):\n    return x * 2\n\nprint(foo(3))\n"
        r = _steps(code, "")
        helper_step = [s for s in r["timeline"] if s["code"].strip() == "return x * 2"][0]
        assert helper_step["event_type"] == "return"
        for s in r["timeline"]:
            assert "递归调用" not in (s.get("narration") or ""), s

    def test_self_call_statement_is_still_recursive(self):
        code = (
            "def countdown(n=3):\n"
            "    if n <= 0:\n"
            "        return 0\n"
            "    countdown(n - 1)\n"
            "    return n\n"
        )
        r = _steps(code, "countdown")
        call_steps = [s for s in r["timeline"] if s["code"].strip() == "countdown(n - 1)"]
        assert call_steps
        assert all(s["event_type"] == "recursive_call" for s in call_steps)
        assert all(s["narration"] == "递归调用 countdown(n - 1)" for s in call_steps)

    def test_assign_from_helper_is_function_call(self):
        code = (
            "def double(x):\n"
            "    return x * 2\n\n"
            "def caller(x=3):\n"
            "    y = double(x)\n"
            "    return y\n"
        )
        r = _steps(code, "caller")
        step = [s for s in r["timeline"] if s["code"].strip() == "y = double(x)"][0]
        assert step["changed"] == []
        assert step["vars"]["y"]["value"] == "6"


class TestTupleAssignNarration:
    """Subscript/attribute targets in a tuple assignment (`a[j], a[j+1] = ...`)
    have no snapshot variable of their own — say the assignment, not `a[j]=?`."""

    def test_subscript_swap_shows_source_not_question_marks(self):
        code = (
            "def sort2(a=[2, 1]):\n"
            "    if a[0] > a[1]:\n"
            "        a[0], a[1] = a[1], a[0]\n"
            "    return a\n"
        )
        r = _steps(code, "sort2")
        step = [s for s in r["timeline"] if "," in s["code"] and "=" in s["code"]][0]
        assert step["narration"] == "同时赋值：a[0], a[1] = a[1], a[0]"
        assert "?" not in step["narration"]

    def test_plain_tuple_unpack_still_shows_values(self):
        code = "def pair(a=1, b=2):\n    x, y = a, b\n    return x + y\n"
        r = _steps(code, "pair")
        step = [s for s in r["timeline"] if s["code"].strip() == "x, y = a, b"][0]
        assert step["narration"] == "同时赋值：x=1, y=2"


class TestNotConditionNarration:
    def test_bool_flag_not_check_is_not_called_empty(self):
        code = (
            "def check():\n"
            "    found = False\n"
            "    if not found:\n"
            "        return 'none yet'\n"
            "    return 'ok'\n"
        )
        r = _steps(code, "check")
        step = [s for s in r["timeline"] if s["code"].strip() == "if not found:"][0]
        assert step["narration"] == "判断：not found → 真"
        assert "为空" not in step["narration"]

    def test_container_not_check_still_says_empty(self):
        code = "def notempty(xs=[1, 2]):\n    if not xs:\n        return 0\n    return len(xs)\n"
        r = _steps(code, "notempty")
        step = [s for s in r["timeline"] if s["code"].strip() == "if not xs:"][0]
        assert "是否为空" in step["narration"]
