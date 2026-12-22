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
