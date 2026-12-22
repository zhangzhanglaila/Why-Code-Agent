"""The bundle endpoint must run the code once and describe the same run to
both tabs — including "try another input" overrides."""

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
    return {"passed": passed, "total": total}"""


class TestBundle:
    def test_replay_reflects_overrides(self):
        from api.services.analysis import build_analysis_bundle
        r = build_analysis_bundle(SCORES, "analyze_scores", "python", {"scores": [1, 2, 3]})
        assert r["success"] is True
        assert r["result"]["value"] == "{'passed': [], 'total': 0}"
        replay = r["replay"]
        # Attribution and causal chain describe the overridden run (10 steps),
        # not the default-input run (which has 20 steps).
        assert replay["attribution"]["total_steps"] == r["total_steps"]
        assert replay["causal_chain"]["failure_point"]["step"] == r["total_steps"] - 1

    def test_single_execution_via_counting(self):
        from api.services import analysis as A
        calls = {"n": 0}
        orig = A.prepare_execution

        def counting(*a, **kw):
            calls["n"] += 1
            return orig(*a, **kw)

        A.prepare_execution = counting
        try:
            r = A.build_analysis_bundle(SCORES, "analyze_scores", "python")
        finally:
            A.prepare_execution = orig
        assert r["success"] is True
        assert calls["n"] == 1

    def test_bundle_has_error_fields_for_crashing_code(self):
        from api.services.analysis import build_analysis_bundle
        code = "def boom(x=1):\n    y = x + 1\n    raise ValueError('bad')\n"
        r = build_analysis_bundle(code, "boom", "python")
        assert r["success"] is True
        assert r["execution_error"]["line"] == 3
        replay = r["replay"]
        assert "ValueError" in " ".join(replay["causal_chain"]["causal_sentences"])
        assert [f["type"] for f in replay["attribution"]["findings"]] == ["exception"]

    def test_plain_insight_endpoint_has_no_replay_block(self):
        from api.services.analysis import build_insight_response
        r = build_insight_response(SCORES, "analyze_scores", "python")
        assert r["success"] is True
        assert "replay" not in r


class TestDetectedPatterns:
    """`detected_patterns` used to be hard-coded `[]`. It now mirrors the
    insight's patterns with the step span where each one happened."""

    def test_patterns_come_with_step_spans(self):
        from api.services.analysis import build_insight_response
        r = build_insight_response(SCORES, "analyze_scores", "python")
        dp = r["detected_patterns"]
        assert dp, "patterns should not be empty for analyze_scores"
        by_name = {p["pattern_name"]: p for p in dp}
        assert set(by_name) == {"accumulation", "building", "selection"}
        for p in dp:
            assert p["display_name"] and any("一" <= ch <= "鿿" for ch in p["display_name"])
            assert 0 <= p["start_step"] <= p["end_step"] < r["total_steps"]
            assert p["key_steps"] and p["key_steps"][0] == p["start_step"]
            assert p["key_steps"][-1] == p["end_step"]
            assert p["key_steps"] == sorted(p["key_steps"])
            assert p["evidence"]

    def test_pattern_span_covers_the_real_steps(self):
        from api.services.analysis import build_insight_response
        r = build_insight_response(SCORES, "analyze_scores", "python")
        by_name = {p["pattern_name"]: p for p in r["detected_patterns"]}
        steps = r["timeline"]
        acc = by_name["accumulation"]
        # Every key step of `accumulation` really updates `total`.
        for idx in acc["key_steps"]:
            assert steps[idx]["code"].strip() == "total += s", steps[idx]
        bld = by_name["building"]
        for idx in bld["key_steps"]:
            assert steps[idx]["code"].strip() == "passed.append(s)", steps[idx]

    def test_no_patterns_is_an_empty_list(self):
        from api.services.analysis import build_insight_response
        r = build_insight_response("def add(a=1, b=2):\n    return a + b\n", "add", "python")
        assert r["detected_patterns"] == []
