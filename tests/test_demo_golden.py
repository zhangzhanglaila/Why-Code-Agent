"""Golden-file regression tests for the flagship demo scenarios.

These guard the product's core promises:
- the login-failure demo reports the config bug as the root cause
- the causal chain contains only meaningful project lines
- recorded steps attribute reads/writes to the right line
- a healthy run is never framed as a failure
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

DEMO_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "demo")

# The demo is the product's promise: the RuntimeError at auth.py:37 must be
# traced back to the negative token_ttl in config.yaml — not to an unrelated
# code line, not into the standard library.
EXPECTED_ROOT_CAUSE = "config:auth.token_ttl"


@pytest.fixture(scope="module")
def demo_results(tmp_path_factory):
    """Run the full demo analysis once; assertions share the result."""
    out_dir = tmp_path_factory.mktemp("demo_output")
    from main import run_analysis
    return run_analysis(
        project_path=DEMO_DIR,
        error_file=os.path.join(DEMO_DIR, "auth.py"),
        error_line=_find_error_line(),
        config_file=os.path.join(DEMO_DIR, "config.yaml"),
        output_dir=str(out_dir),
    )


def _find_error_line() -> int:
    with open(os.path.join(DEMO_DIR, "auth.py"), "r", encoding="utf-8") as f:
        for i, line in enumerate(f, 1):
            if "raise RuntimeError" in line:
                return i
    raise AssertionError("demo auth.py no longer contains the RuntimeError line")


class TestDemoRootCause:
    def test_root_cause_is_the_config_bug(self, demo_results):
        chain = demo_results["chain"]
        assert chain, "demo produced no causal chain"
        assert chain[-1]["node_id"] == EXPECTED_ROOT_CAUSE

    def test_error_line_starts_the_chain(self, demo_results):
        chain = demo_results["chain"]
        assert chain[0]["code_content"].strip().startswith("raise RuntimeError")

    def test_chain_stays_out_of_the_standard_library(self, demo_results):
        python_lib = os.path.normcase(os.path.dirname(os.__file__))
        for link in demo_results["chain"]:
            path = os.path.normcase(os.path.abspath(link["file_path"]))
            assert not path.startswith(python_lib), (
                f"stdlib file leaked into the chain: {link['file_path']}"
            )

    def test_chain_has_no_boring_lines(self, demo_results):
        for link in demo_results["chain"]:
            code = (link["code_content"] or "").strip()
            assert code, f"empty line in chain: {link['node_id']}"
            first = code.split()[0] if code.split() else ""
            assert first not in {"def", "class", "import", "from", "async"}, (
                f"definition line in chain: {link['node_id']}"
            )

    def test_chain_is_a_story_not_a_tree(self, demo_results):
        assert len(demo_results["chain"]) <= 10

    def test_rule_based_analysis_names_the_config(self, demo_results):
        root_cause = demo_results["root_cause"]
        assert "config" in root_cause.get("root_cause", "").lower()
        assert root_cause.get("source") == "rule_based"
        assert root_cause.get("symptom") and "N/A" not in root_cause["symptom"]


class TestRecorderAlignment:
    """Steps must attribute writes to the line that wrote them, not the
    following one (settrace line events fire before execution)."""

    def test_fibonacci_writes_land_on_their_lines(self):
        from demo.timeline_demo import fibonacci
        from dynamic.runtime.recorder import record_function

        target = os.path.abspath(fibonacci.__code__.co_filename)
        _, timeline = record_function(fibonacci, target_files={target})

        by_code = {}
        for step in timeline.steps:
            by_code.setdefault(step.code_line.strip(), []).append(step)

        assert by_code["memo = {}"][0].new_vars == ["memo"]
        assert by_code["a, b = 0, 1"][0].new_vars == ["a", "b"]
        for step in by_code["memo[i] = a"]:
            assert "memo" in step.changed_vars, f"step {step.step_index} lost memo write"
        for step in by_code["a, b = b, a + b"]:
            assert set(step.changed_vars) <= {"a", "b"}
        for_steps = by_code["for i in range(n):"]
        # The first arrival creates i; re-entries update it. The final check
        # that exits the loop writes nothing — and that's correct.
        assert "i" in for_steps[0].new_vars
        for step in for_steps[1:-1]:
            assert "i" in step.changed_vars, f"step {step.step_index} lost i update"
        assert for_steps[-1].changed_vars == [] and for_steps[-1].new_vars == []

    def test_recorder_never_traces_itself(self):
        from demo.timeline_demo import fibonacci
        from dynamic.runtime.recorder import record_function

        _, timeline = record_function(fibonacci)
        for step in timeline.steps:
            assert "recorder" not in os.path.basename(step.file_path), (
                f"recorder internals leaked into the timeline: {step.file_path}"
            )


class TestHealthyRunSemantics:
    def test_normal_run_is_not_a_failure(self):
        from demo.timeline_demo import fibonacci
        from dynamic.runtime.recorder import record_function
        from dynamic.semantic.causal_chain import CausalChainEngine

        target = os.path.abspath(fibonacci.__code__.co_filename)
        result, timeline = record_function(fibonacci, target_files={target})

        steps_data = []
        for step in timeline.steps:
            var_states = {
                name: {"value": snap.value_repr, "type": snap.value_type}
                for name, snap in step.variables.items()
            }
            steps_data.append({
                "index": step.step_index,
                "line": step.line_number,
                "code": step.code_line,
                "changed": step.changed_vars,
                "new_vars": step.new_vars,
                "vars": var_states,
                "ast_reads": step.ast_reads,
                "ast_writes": step.ast_writes,
            })

        analysis = CausalChainEngine.analyze(steps_data)
        roles = {link["role"] for link in analysis["causal_chain"]}
        assert "root_cause" not in roles and "failure_point" not in roles
        assert "root cause" not in " ".join(analysis["causal_sentences"]).lower()
        assert analysis["divergence_point"] is None
        assert analysis["target_var"] == "memo"
