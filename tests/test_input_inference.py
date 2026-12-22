"""Tests for entrypoint resolution and argument inference.

Pasting real code should either run with sensible sample inputs, or ask the
user for the values it cannot guess — never crash with a TypeError on None.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class TestUsageBasedInference:
    def test_two_strings_in_concatenation(self):
        from api.services.analysis import build_insight_response
        code = 'def greet(person, greeting):\n    return greeting + " " + person\n'
        r = build_insight_response(code, "greet", "python")
        assert r["success"] is True, r.get("error")
        assert r["result"]["type"] == "str"
        assert all(i["kind"] == "string" for i in r["inputs"])

    def test_plain_numbers(self):
        from api.services.analysis import build_insight_response
        r = build_insight_response("def add(x, y):\n    return x + y\n", "add", "python")
        assert r["success"] is True
        assert r["result"]["value"] == "10"

    def test_chinese_parameter_names(self):
        from api.services.analysis import build_insight_response
        code = "def 求和(列表):\n    总 = 0\n    for x in 列表:\n        总 += x\n    return 总\n"
        r = build_insight_response(code, "求和", "python")
        assert r["success"] is True
        assert r["result"]["type"] == "int"
        assert r["inputs"][0]["kind"] == "array"

    def test_string_method_and_loop_and_dict(self):
        from api.input_inference import infer_args
        ns: dict = {}
        cases = {
            "def f(text):\n    return text.split()\n": ("text", "string"),
            "def f(items):\n    return [x * 2 for x in items]\n": ("items", "array"),
            "def f(table, key):\n    return table.get(key)\n": ("table", "dict"),
            "def f(n):\n    return n - 1\n": ("n", "number"),
        }
        for code, (param, expected) in cases.items():
            exec(code, ns)
            _, meta = infer_args(ns["f"], code)
            assert meta["classifications"][param] == expected, (code, meta)

    def test_unguessable_parameter_asks_for_input(self):
        from api.services.analysis import build_insight_response
        code = "def forward(a, b):\n    return b(a)\n"
        r = build_insight_response(code, "forward", "python")
        assert r["success"] is False
        assert r["error_type"] == "NeedsInputError"
        assert [i["name"] for i in r["needed_inputs"]] == ["a", "b"]

    def test_supplied_inputs_unblock_the_run(self):
        from api.services.analysis import build_insight_response
        code = "def forward(a, b):\n    return len(a) + b\n"
        r = build_insight_response(code, "forward", "python", {"a": [1, 2, 3], "b": 1})
        assert r["success"] is True, r.get("error")
        assert r["result"]["value"] == "4"
        assert [i["source"] for i in r["inputs"]] == ["override", "override"]


class TestClassMethods:
    STACK = (
        "class Stack:\n"
        "    def __init__(self):\n"
        "        self.items = []\n"
        "    def push(self, x):\n"
        "        self.items.append(x)\n"
        "    def pop(self):\n"
        "        return self.items.pop()\n"
    )

    def test_method_is_analyzed_as_entry(self):
        from api.services.analysis import build_insight_response
        r = build_insight_response(self.STACK, "", "python")
        assert r["success"] is True, r.get("error")
        # Last public method of the only class is the entry: pop() on an
        # empty stack raises — the error is explained, not hidden.
        assert r["func_name"] == "pop"
        assert r["execution_error"]["type"] == "IndexError"

    def test_explicit_class_method_name(self):
        from api.services.analysis import build_insight_response
        r = build_insight_response(self.STACK, "Stack.push", "python")
        assert r["success"] is True, r.get("error")
        assert r["func_name"] == "push"
        assert r["inputs"][0]["name"] == "x"


class TestUnsupportedLanguage:
    def test_javascript_is_rejected_plainly(self):
        from api.services.analysis import build_insight_response
        r = build_insight_response("function add(a, b) { return a + b }", "", "javascript")
        assert r["success"] is False
        assert "Python" in r["error"]
