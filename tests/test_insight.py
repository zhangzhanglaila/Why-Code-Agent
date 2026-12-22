"""The understanding tab's headline and the "why this result" summary must
describe what actually happened — not pattern names, not other frames'

variables, and not a loop variable as if it were an accumulator."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

SCORES = """def analyze_scores(scores=[45, 82, 67, 93, 58]):
    passed = []
    total = 0
    for s in scores:
        if s >= 60:
            passed.append(s)
            total += s
    average = total / len(passed) if passed else 0
    return {"passed": passed, "average": average}"""

FILTER_SORT = """def process_data():
    arr = [3, 1, 4, 1, 5, 9, 2, 6]
    result = []
    for item in arr:
        if item > 3:
            result.append(item)
    sorted_result = sorted(result)
    return sum(sorted_result)"""

FIB = """def fibonacci(n=8):
    a, b = 0, 1
    for _ in range(n):
        a, b = b, a + b
    return a"""

FACT = """def factorial(n=5):
    if n <= 1:
        return 1
    return n * factorial(n - 1)"""

PLAIN_ADD = """def add(a=1, b=2):
    return a + b"""


def _run(code, func_name=""):
    from api.services.analysis import build_insight_response
    r = build_insight_response(code, func_name, "python")
    assert r["success"] is True, r.get("error")
    return r


class TestInsightOneLiner:
    def test_headline_is_chinese_and_has_no_internal_slang(self):
        for code, name in ((SCORES, "analyze_scores"), (FILTER_SORT, "process_data"),
                           (FIB, "fibonacci"), (FACT, "factorial"), (PLAIN_ADD, "add")):
            r = _run(code, name)
            one = r["insight"].one_liner
            assert one and any("一" <= ch <= "鿿" for ch in one), one
            for slang in ("accumulation", "building", "selection", "filter_accumulate",
                          "sort_transform", "general", "unknown"):
                assert slang not in one, (one, slang)

    def test_loop_variable_is_not_called_an_accumulator(self):
        r = _run(FILTER_SORT, "process_data")
        names = [p.name for p in r["insight"].patterns]
        assert "accumulation" not in names
        assert "item" not in r["insight"].one_liner

    def test_swap_variables_are_not_called_accumulators(self):
        r = _run(FIB, "fibonacci")
        names = [p.name for p in r["insight"].patterns]
        assert "accumulation" not in names

    def test_real_accumulator_still_detected(self):
        r = _run(SCORES, "analyze_scores")
        names = [p.name for p in r["insight"].patterns]
        assert "accumulation" in names
        assert r["insight"].algorithm_type == "filter_accumulate"
        acc = next(p for p in r["insight"].patterns if p.name == "accumulation")
        assert acc.description.startswith("total")

    def test_scores_one_liner_names_the_parameter(self):
        one = _run(SCORES, "analyze_scores")["insight"].one_liner
        assert "scores" in one
        assert "total" in one
        assert "把 scores 逐个过一遍" in one


class TestResultSummary:
    def test_recursion_summary_does_not_mix_frames(self):
        r = _run(FACT, "factorial")
        exp = r["explanation"]
        assert "自己调用自己" in exp["summary"]
        # `n` is 5 in the outer frame the whole time; it never "changed to 5".
        assert "变成了 5" not in exp["summary"]
        ns = [l for l in exp["lineage"] if l["variable"] == "n"]
        assert len(ns) == 1 and ns[0]["event"] == "created" and ns[0]["value"] == "5"

    def test_scores_summary_names_a_returned_variable(self):
        exp = _run(SCORES, "analyze_scores")["explanation"]
        assert "passed" in exp["summary"] or "average" in exp["summary"]
        # The summary should not claim a loop variable is the key change.
        assert " s 变成" not in exp["summary"]

    def test_filter_sort_lineage_keeps_iterable_drops_loop_variable(self):
        exp = _run(FILTER_SORT, "process_data")["explanation"]
        vars_ = {l["variable"] for l in exp["lineage"]}
        assert "arr" in vars_
        assert "item" not in vars_
        assert "result" in vars_

    def test_direct_return_names_the_return_line(self):
        exp = _run(PLAIN_ADD, "add")["explanation"]
        assert "return a + b" in exp["summary"]

    def test_normal_summary_is_not_error_text(self):
        exp = _run(SCORES, "analyze_scores")["explanation"]
        assert "出错" not in exp["summary"]
        assert "叫停" not in exp["summary"]


class TestNoneAndScriptWording:
    """A function without `return` did not "return None" — it never returned
    anything. A top-level script is "这段代码", not the synthetic `__main__()`.
    A helper's return is not the caller's result."""

    def test_implicit_none_says_no_return_statement(self):
        r = _run("def f(x=1):\n    y = x + 1\n", "f")
        one = r["insight"].one_liner
        summary = r["explanation"]["summary"]
        for text in (one, summary, r["insight"].explanation_levels["level3_insight"]):
            assert "没有写 return" in text
            assert "返回 None" not in text
            assert "空值（None）" not in text
        # The final state is the outcome when there is no return value.
        assert "y = 2" in one

    def test_explicit_return_none_still_says_returns_none(self):
        r = _run("def f(x=1):\n    y = x + 1\n    return None\n", "f")
        assert "最后返回 None" in r["insight"].one_liner
        assert "没有写 return" not in r["insight"].one_liner

    def test_pattern_headline_for_implicit_none_does_not_claim_a_return(self):
        r = _run(
            "def collect(xs=[1, 2, 3]):\n    out = []\n    for x in xs:\n        out.append(x)\n",
            "collect",
        )
        one = r["insight"].one_liner
        assert "没有写 return" in one
        assert "最后返回 None" not in one
        assert "空值（None）" not in one

    def test_script_never_shows_dunder_main(self):
        for code in ("x = 5\ny = x + 1\n", "print('hi')\n",
                     "total = 0\nfor i in range(5):\n    total += i\n"):
            r = _run(code, "")
            for text in (r["insight"].one_liner, r["explanation"]["summary"],
                         r["insight"].explanation_levels["level3_insight"]):
                assert "__main__" not in text, text
            assert "这段代码" in r["insight"].one_liner

    def test_script_reports_final_state(self):
        r = _run("x = 5\ny = x + 1\n", "")
        assert "x = 5" in r["insight"].one_liner
        assert "y = 6" in r["insight"].one_liner
        assert "没有返回值" in r["insight"].one_liner

    def test_helper_return_is_not_attributed_to_caller(self):
        r = _run("def foo(x):\n    return x * 2\n\nprint(foo(3))\n", "")
        summary = r["explanation"]["summary"]
        assert "return x * 2" not in summary
        assert "由 `" not in summary
        assert "没有返回值" in summary

    def test_named_function_returning_helper_result_is_attributed_to_return_line(self):
        code = "def double(x=3):\n    return x * 2\n\ndef outer(x=3):\n    return double(x)\n"
        r = _run(code, "outer")
        assert "return double(x)" in r["explanation"]["summary"]
        assert "return x * 2" not in r["explanation"]["summary"]

    def test_error_headline_for_script_has_no_dunder_main(self):
        r = _run("x = 1\nz = x / 0\n", "")
        assert "__main__" not in r["insight"].one_liner
        assert "这段代码" in r["insight"].one_liner
        assert "第 2 行" in r["insight"].one_liner
