"""Entry-point detection for code people actually paste: module constants,
`if __name__ == "__main__":` guards, and classes next to functions must not
turn a real function into an empty `__main__` script."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class TestEntrypointDetection:
    def test_constant_next_to_function_runs_the_function(self):
        from api.services.analysis import build_insight_response
        code = "PI = 3.14\n\ndef area(r=2):\n    return PI * r * r\n"
        r = build_insight_response(code, "", "python")
        assert r["success"] is True
        assert r["func_name"] == "area"
        assert r["result"]["value"] == "12.56"

    def test_list_constant_next_to_function_runs_the_function(self):
        from api.services.analysis import build_insight_response
        code = "NUMS = [3, 1, 2]\n\ndef total():\n    return sum(NUMS)\n"
        r = build_insight_response(code, "", "python")
        assert r["success"] is True
        assert r["func_name"] == "total"
        assert r["result"]["value"] == "6"

    def test_main_guard_does_not_hide_the_function(self):
        from api.services.analysis import build_insight_response
        code = (
            "def foo(x=3):\n    return x * 2\n\n"
            "if __name__ == '__main__':\n    print(foo(3))\n"
        )
        r = build_insight_response(code, "", "python")
        assert r["success"] is True
        assert r["func_name"] == "foo"
        assert r["result"]["value"] == "6"

    def test_real_top_level_call_is_still_a_script(self):
        from api.services.analysis import build_insight_response
        code = "def foo(x=3):\n    return x * 2\n\nprint(foo(3))\n"
        r = build_insight_response(code, "", "python")
        assert r["success"] is True
        assert r["func_name"] == "__main__"
        # The call inside the script is recorded too.
        assert any(s["code"].strip() == "return x * 2" for s in r["timeline"])

    def test_bare_script_still_runs(self):
        from api.services.analysis import build_insight_response
        r = build_insight_response("x = 1\ny = x + 2\n", "", "python")
        assert r["success"] is True
        assert r["func_name"] == "__main__"
        assert {s["line"] for s in r["timeline"]} >= {1, 2}

    def test_class_method_entry_still_works(self):
        from api.services.analysis import build_insight_response
        code = (
            "class Stack:\n"
            "    def __init__(self):\n"
            "        self.items = []\n\n"
            "    def push(self, x):\n"
            "        self.items.append(x)\n"
            "        return len(self.items)\n"
        )
        r = build_insight_response(code, "", "python")
        assert r["success"] is True
        assert r["func_name"] == "push"
        assert r["result"]["value"] == "1"
