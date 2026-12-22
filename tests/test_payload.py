"""The browser payload must stay small even for a runaway 2000-step run —
bookkeeping fields stay server-side, and the steps list is sent once (not
duplicated as both `timeline` and `steps`)."""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

SPIN = """def spin(n=5000):
    total = 0
    for i in range(n):
        total += i
    return total
"""


class TestSlimPayload:
    def test_runaway_bundle_stays_small(self):
        from api.services.analysis import build_analysis_bundle
        r = build_analysis_bundle(SPIN, "spin", "python")
        assert r["success"] is True
        assert r["limit"]["reason"] == "steps"
        assert 0 < len(r["timeline"]) <= 2000
        # Was ~3.7 MB before slimming; keep a generous ceiling.
        encoded = json.dumps(r, ensure_ascii=False, default=str)
        assert len(encoded) < 1_800_000, len(encoded)

    def test_steps_not_duplicated(self):
        from api.services.analysis import build_analysis_bundle
        r = build_analysis_bundle(SPIN, "spin", "python")
        assert "steps" not in r
        assert isinstance(r["timeline"], list) and r["timeline"]

    def test_fields_the_ui_needs_are_still_there(self):
        from api.services.analysis import build_analysis_bundle
        r = build_analysis_bundle(SPIN, "spin", "python")
        step = r["timeline"][1]
        for key in ("index", "line", "code", "func", "vars", "changed", "new_vars",
                    "removed", "depth", "call_id", "ast_reads", "block_id",
                    "event_type", "narration", "semantic_tags"):
            assert key in step, key
        # vars keep only what the UI renders
        for snap in step["vars"].values():
            assert set(snap) == {"value", "type", "changed", "is_new"}

    def test_bookkeeping_fields_are_dropped(self):
        from api.services.analysis import build_analysis_bundle
        r = build_analysis_bundle(SPIN, "spin", "python")
        step = r["timeline"][1]
        for heavy in ("ssa_versions", "memory_id", "container_deltas",
                      "alias_groups", "mutated", "rebound", "indent"):
            assert heavy not in step, heavy
        assert "memory_id" not in next(iter(step["vars"].values()))

    def test_plain_insight_response_is_slimmed_too(self):
        from api.services.analysis import build_insight_response
        r = build_insight_response(SPIN, "spin", "python")
        assert "steps" not in r
        assert "ssa_versions" not in r["timeline"][1]
