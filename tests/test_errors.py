"""Tests for abnormal runs: exceptions, runaway loops, syntax errors.

A crash is the moment a learner most needs the explanation — the analysis
must still return a replayable timeline plus a plain-language error, and a
runaway submission must never hang the service.
"""

import os
import re
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class TestExceptionPath:
    def test_raised_error_is_reported_with_line_and_steps(self):
        from api.services.analysis import build_insight_response
        code = (
            "def boom(x=1):\n"
            "    y = x + 1\n"
            "    raise ValueError('bad')\n"
        )
        r = build_insight_response(code, "boom", "python")
        assert r["success"] is True
        err = r["execution_error"]
        assert err["type"] == "ValueError"
        assert err["message"] == "bad"
        assert err["line"] == 3
        # The two lines before the raise are replayable.
        assert [s["line"] for s in r["timeline"]] == [2, 3]
        assert r["timeline"][0]["narration"] == "y = 2"
        assert "ValueError" in r["timeline"][1]["narration"]
        assert r["result"] is None
        assert "第 3 行" in r["insight"].one_liner
        assert r["insight"].algorithm_type == "error"
        assert "第 3 行" in r["explanation"]["summary"]

    def test_zero_division_inside_loop_has_no_placeholders(self):
        from api.services.analysis import build_insight_response
        code = (
            "def ratios(nums=[2, 1, 0]):\n"
            "    out = []\n"
            "    for n in nums:\n"
            "        out.append(10 / n)\n"
            "    return out\n"
        )
        r = build_insight_response(code, "ratios", "python")
        assert r["success"] is True
        assert r["execution_error"]["type"] == "ZeroDivisionError"
        assert r["execution_error"]["line"] == 4
        for s in r["timeline"]:
            assert not re.search(r"\?|\.\.\.", s.get("narration") or ""), s["narration"]

    def test_top_level_error_reports_line(self):
        from api.services.analysis import build_insight_response
        r = build_insight_response("x = 1\nz = x / 0\n", "", "python")
        assert r["success"] is True
        assert r["execution_error"]["line"] == 2

    def test_failure_attribution_reports_exception(self):
        from api.services.analysis import prepare_execution, build_steps_data
        from dynamic.semantic.failure_attribution import FailureAttribution
        code = "def boom(x=1):\n    y = x + 1\n    raise ValueError('bad')\n"
        _, _, tl, _, path = prepare_execution(code, "boom", "python")
        try:
            attr = FailureAttribution.analyze(
                build_steps_data(tl), error=tl.error, limit_reason=tl.limit_reason,
            )
            types = [f["type"] for f in attr["findings"]]
            assert types == ["exception"]
            assert attr["severity"] == "critical"
            assert "第 3 行" in attr["summary"] or "ValueError" in attr["findings"][0]["description"]
        finally:
            if path:
                os.unlink(path)

    def test_causal_chain_names_the_error(self):
        from api.services.analysis import prepare_execution, build_steps_data
        from dynamic.semantic.causal_chain import CausalChainEngine
        code = "def boom(x=1):\n    y = x + 1\n    raise ValueError('bad')\n"
        _, _, tl, _, path = prepare_execution(code, "boom", "python")
        try:
            analysis = CausalChainEngine.analyze(
                build_steps_data(tl), block_meta=tl.block_meta,
                error=tl.error, limit_reason=tl.limit_reason,
            )
            joined = " ".join(analysis["causal_sentences"])
            assert "ValueError" in joined
            assert "第 3 行" in joined
        finally:
            if path:
                os.unlink(path)


class TestRunawayProtection:
    def test_infinite_loop_stops_quickly(self):
        from api.services.analysis import build_insight_response
        code = "def spin():\n    while True:\n        pass\n"
        t0 = time.time()
        r = build_insight_response(code, "spin", "python")
        elapsed = time.time() - t0
        assert elapsed < 5, f"took {elapsed:.1f}s"
        assert r["success"] is True
        assert r["limit"]["reason"] == "steps"
        assert 0 < r["total_steps"] <= 2000
        assert r["result"] is None
        assert "叫停" in r["insight"].one_liner

    def test_aborted_loop_has_causal_sentence(self):
        from api.services.analysis import prepare_execution, build_steps_data
        from dynamic.semantic.causal_chain import CausalChainEngine
        code = "def spin():\n    while True:\n        pass\n"
        _, _, tl, _, path = prepare_execution(code, "spin", "python")
        try:
            analysis = CausalChainEngine.analyze(
                build_steps_data(tl), block_meta=tl.block_meta,
                error=tl.error, limit_reason=tl.limit_reason,
            )
            assert analysis["success"] is True
            assert "叫停" in " ".join(analysis["causal_sentences"])
        finally:
            if path:
                os.unlink(path)

    def test_recursion_stops_too(self):
        from api.services.analysis import prepare_execution
        code = (
            "def boom(n=0):\n"
            "    return boom(n + 1)\n"
        )
        t0 = time.time()
        _, _, tl, _, path = prepare_execution(code, "boom", "python")
        elapsed = time.time() - t0
        try:
            assert elapsed < 5
            # Either the step/time cap fires first, or Python's own
            # RecursionError ends the run — both are caught with a timeline.
            assert tl.limit_reason in ("steps", "time") or (tl.error or {}).get("type") == "RecursionError"
            assert len(tl.steps) > 0
        finally:
            if path:
                os.unlink(path)

    def test_tight_one_line_loop_stops_too(self):
        # `while True: pass` fires no further line events on Python 3.10 after
        # the first one, so the trace hook's own deadline check never runs —
        # the wall-clock watchdog must abort it instead.
        from api.services.analysis import build_insight_response
        code = "def spin():\n    while True: pass\n"
        t0 = time.time()
        r = build_insight_response(code, "spin", "python")
        elapsed = time.time() - t0
        assert elapsed < 6, f"took {elapsed:.1f}s"
        assert r["success"] is True
        assert r["limit"]["reason"] == "time"
        assert "叫停" in r["insight"].one_liner

    def test_one_line_loop_with_work_stops_too(self):
        from api.services.analysis import build_insight_response
        code = "def spin():\n    i = 0\n    while True: i += 1\n"
        t0 = time.time()
        r = build_insight_response(code, "spin", "python")
        elapsed = time.time() - t0
        assert elapsed < 6, f"took {elapsed:.1f}s"
        assert r["success"] is True
        assert r["limit"]["reason"] == "time"

    def test_watchdog_does_not_leak_into_later_calls(self):
        # After a timed-out run, ordinary code must still run normally.
        from dynamic.runtime.recorder import record_function
        from api.services.analysis import build_insight_response

        def spin():
            while True:
                pass

        record_function(spin, time_limit=0.2)
        r = build_insight_response("def add(a=1, b=2):\n    return a + b\n", "add", "python")
        assert r["success"] is True
        assert r["result"]["value"] == "3"


class TestSyntaxErrors:
    def test_syntax_error_is_plain_and_located(self):
        from api.services.analysis import build_insight_response
        r = build_insight_response("def f(:\n    pass\n", "", "python")
        assert r["success"] is False
        assert "第 1 行" in r["error"]
        assert "语法错误" in r["error"]

    def test_second_line_syntax_error(self):
        from api.services.analysis import build_insight_response
        r = build_insight_response("def f():\n    if x\n        pass\n", "f", "python")
        assert r["success"] is False
        assert "第 2 行" in r["error"]

    def test_top_level_runtime_error_is_reported_at_import(self):
        from api.services.analysis import build_insight_response
        r = build_insight_response("x = 1 / 0\ndef f():\n    return x\n", "f", "python")
        assert r["success"] is False
        assert "第 1 行" in r["error"] or "ZeroDivisionError" in r["error"]
