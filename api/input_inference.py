"""Input inference: auto-generate mock arguments so user-defined functions
can be traced without requiring the user to also provide a call site.

Pipeline:
  1. inspect.signature → get parameter names & defaults
  2. ast.parse → find attribute accesses (.next, .left, .val, etc.)
  3. Map param name + AST hints → mock value type
  4. Generate mock object with required attributes
"""

from __future__ import annotations
import ast
import inspect
import textwrap
from typing import Any, Callable, Dict, List, Optional, Set, Tuple


# ── Mock factories ──────────────────────────────────────────────────────

def _make_linked_list(values=(1, 2, 3)) -> Any:
    """Build a singly-linked list: node(val) -> node(val) -> ... -> None.
    Returns the head node.
    """
    class _ListNode:
        def __init__(self, val, next=None):
            self.val = val
            self.next = next
        def __repr__(self):
            return f"{self.val} -> {self.next.val if self.next else 'None'}"

    nodes = [_ListNode(v) for v in values]
    for i in range(len(nodes) - 1):
        nodes[i].next = nodes[i + 1]
    return nodes[0]


def _make_binary_tree() -> Any:
    """Build a small binary tree:
          1
         / \
        2   3
       / \
      4   5
    Returns the root node.
    """
    class _TreeNode:
        def __init__(self, val, left=None, right=None):
            self.val = val
            self.left = left
            self.right = right
        def __repr__(self):
            return f"TreeNode({self.val})"

    root = _TreeNode(1)
    root.left = _TreeNode(2)
    root.right = _TreeNode(3)
    root.left.left = _TreeNode(4)
    root.left.right = _TreeNode(5)
    return root


def _make_array() -> list:
    return [3, 1, 4, 1, 5, 9, 2, 6]


def _make_dict() -> dict:
    return {"a": 1, "b": 2, "c": 3}


# ── AST analysis ────────────────────────────────────────────────────────

def _collect_ast_hints(func_node: ast.FunctionDef) -> dict:
    """Walk the function body and collect structural hints.

    Returns dict with keys:
      - attr_accesses: set of attribute names accessed (e.g. {"next", "val", "left"})
      - has_recursion: bool
      - subscript_targets: set of names that are indexed (e.g. {"arr"})
      - method_calls: set of method names called (e.g. {"append", "pop"})
    """
    hints: dict = {
        "attr_accesses": set(),
        "has_recursion": False,
        "subscript_targets": set(),
        "method_calls": set(),
    }

    for node in ast.walk(func_node):
        # Attribute access: obj.attr
        if isinstance(node, ast.Attribute):
            hints["attr_accesses"].add(node.attr)

        # Self-call → recursion
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id == func_node.name:
                hints["has_recursion"] = True

        # Subscript: obj[key]
        if isinstance(node, ast.Subscript):
            if isinstance(node.value, ast.Name):
                hints["subscript_targets"].add(node.value.id)

        # Method call: obj.method()
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute):
                hints["method_calls"].add(node.func.attr)

    return hints


# ── Parameter → mock mapping ────────────────────────────────────────────

_LINKED_LIST_NAMES = {"head", "node", "curr", "current", "first", "root", "start", "ptr", "list_node", "n1"}
_TREE_NAMES = {"root", "tree_root", "tree", "node", "parent"}
_ARRAY_NAMES = {"arr", "array", "nums", "numbers", "data", "items", "values", "elements", "seq", "lst"}
_STRING_NAMES = {"s", "t", "text", "string", "name", "key", "pattern", "word", "path", "needle", "haystack"}
_NUMERIC_NAMES = {"n", "size", "count", "x", "num", "val", "value", "limit", "k", "target", "idx", "index"}
# Chinese parameter names are just as common in teaching snippets.
_ARRAY_NAMES_ZH = ("列表", "数组", "序列", "数据", "元素", "集合")
_STRING_NAMES_ZH = ("文本", "字符串", "名字", "姓名", "文字", "句子", "单词")
_NUMERIC_NAMES_ZH = ("数字", "个数", "次数", "数量", "目标", "大小", "长度", "索引", "下标", "值")
_TREE_NAMES_ZH = ("树", "根节点", "根")
_LINKED_LIST_NAMES_ZH = ("链表", "头节点", "节点")

_STR_METHODS = {"split", "strip", "lstrip", "rstrip", "lower", "upper", "title", "replace",
                "startswith", "endswith", "find", "rfind", "format", "join", "isdigit", "isalpha"}
_LIST_METHODS = {"append", "extend", "insert", "remove", "sort", "reverse", "index"}
_DICT_METHODS = {"items", "keys", "values", "get", "update", "setdefault", "popitem"}
_ITERABLE_BUILTINS = {"enumerate", "list", "sorted", "set", "tuple", "sum", "min", "max",
                      "any", "all", "zip", "map", "filter", "len", "reversed"}


def _annotation_type(annotation: Any) -> str | None:
    """Map common Python annotations to mock categories."""
    if annotation is inspect.Parameter.empty:
        return None

    origin = getattr(annotation, "__origin__", None)
    if annotation is str or annotation == "str":
        return "string"
    if annotation in (int, float) or annotation in ("int", "float"):
        return "number"
    if annotation is bool or annotation == "bool":
        return "bool"
    if annotation in (list, tuple, set) or origin in (list, tuple, set):
        return "array"
    if annotation is dict or origin is dict:
        return "dict"
    return None


def _usage_signals(param_name: str, func_node: ast.FunctionDef) -> Dict[str, int]:
    """How the function body uses a parameter — flows to a type.

    For example `for x in nums:` says nums is iterable (an array),
    `text.split()` says text is a string, `count + 1` says count is a number.
    """
    signals: Dict[str, int] = {}

    def add(kind: str) -> None:
        signals[kind] = signals.get(kind, 0) + 1

    parents: Dict[ast.AST, ast.AST] = {}
    for parent in ast.walk(func_node):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent

    # Names of locals initialized from a string/number constant, so that
    # `total = ""` + `total += text` tells us text is a string.
    const_typed: Dict[str, str] = {}
    for node in ast.walk(func_node):
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if isinstance(target, ast.Name) and isinstance(node.value, ast.Constant):
                if isinstance(node.value.value, str):
                    const_typed[target.id] = "string"
                elif isinstance(node.value.value, (int, float)) and not isinstance(node.value.value, bool):
                    const_typed[target.id] = "number"

    def binop_chain_types(node: ast.AST) -> set:
        """Types implied by constants in an Add-chain containing `node`."""
        found: set = set()
        cur: ast.AST = node
        while cur in parents:
            up = parents[cur]
            if isinstance(up, ast.BinOp):
                other = up.right if up.left is cur else up.left
                if isinstance(up.op, ast.Add):
                    for sub in ast.walk(other):
                        if isinstance(sub, ast.Constant):
                            if isinstance(sub.value, str):
                                found.add("string")
                            elif isinstance(sub.value, (int, float)) and not isinstance(sub.value, bool):
                                found.add("number")
                cur = up
            elif isinstance(up, (ast.Expr, ast.Assign, ast.Return, ast.Compare, ast.If, ast.Call)):
                if isinstance(up, ast.Call) and node in up.args:
                    pass
                break
            else:
                cur = up
        return found

    for node in ast.walk(func_node):
        if not (isinstance(node, ast.Name) and node.id == param_name):
            continue
        parent = parents.get(node)
        if parent is None:
            continue

        if isinstance(parent, ast.For) and parent.iter is node:
            add("iterable")
        elif isinstance(parent, ast.comprehension) and parent.iter is node:
            add("iterable")
        elif isinstance(parent, ast.Starred):
            add("iterable")
        elif isinstance(parent, ast.Call) and node in parent.args:
            fn = parent.func
            if isinstance(fn, ast.Name) and fn.id in _ITERABLE_BUILTINS:
                if fn.id == "len":
                    add("sized")
                else:
                    add("iterable")
            elif isinstance(fn, ast.Attribute):
                # e.g. some_dict.get(param)
                if fn.attr in ("get", "pop"):
                    add("string")
        elif isinstance(parent, ast.Attribute) and parent.value is node:
            grand = parents.get(parent)
            if isinstance(grand, ast.Call) and grand.func is parent:
                attr = parent.attr
                if attr in _STR_METHODS:
                    add("string")
                elif attr in _LIST_METHODS:
                    add("array")
                elif attr in _DICT_METHODS:
                    add("dict")
        elif isinstance(parent, ast.Subscript) and parent.value is node:
            if isinstance(parent.ctx, ast.Store) or (
                isinstance(parents.get(parent), ast.Assign)
                and parent in getattr(parents.get(parent), "targets", [])
            ):
                add("dict")  # d[k] = v → mapping
            else:
                add("subscript")
        elif isinstance(parent, ast.BinOp):
            if isinstance(parent.op, ast.Add):
                # Look at the whole Add-chain: `greeting + " " + person`
                # contains a string constant, so both operands are strings.
                for kind in binop_chain_types(node) or {"add"}:
                    add(kind)
            elif isinstance(parent.op, ast.Mult):
                other = parent.right if parent.left is node else parent.left
                if isinstance(other, ast.Constant) and isinstance(other.value, str):
                    add("sized_repeat")  # "ab" * 3
                else:
                    add("number")
            elif isinstance(parent.op, (ast.Sub, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow)):
                add("number")
        elif isinstance(parent, ast.AugAssign) and parent.value is node:
            target_kind = const_typed.get(parent.target.id) if isinstance(parent.target, ast.Name) else None
            if isinstance(parent.op, ast.Add):
                if target_kind:
                    add(target_kind)
                elif isinstance(parent.value, ast.Constant) and isinstance(parent.value.value, str):
                    add("string")
                else:
                    add("add")
            else:
                add("number")
        elif isinstance(parent, ast.AugAssign) and parent.target is node:
            if isinstance(parent.op, ast.Add):
                if isinstance(parent.value, ast.Constant) and isinstance(parent.value.value, str):
                    add("string")
                else:
                    add("add")
            else:
                add("number")
        elif isinstance(parent, ast.Compare):
            others = [parent.left] + list(parent.comparators)
            for o in others:
                if o is node:
                    continue
                if isinstance(o, ast.Constant):
                    if isinstance(o.value, str):
                        add("string")
                    elif isinstance(o.value, (int, float)) and not isinstance(o.value, bool):
                        add("number")
        elif isinstance(parent, ast.UnaryOp) and isinstance(parent.op, ast.USub):
            add("number")
        elif isinstance(parent, ast.JoinedStr):
            add("string")

    return signals


def _classify_from_signals(signals: Dict[str, int]) -> Optional[str]:
    """Pick the type the body's usage points to, or None if it's unclear."""
    if not signals:
        return None
    # 'add' alone (`a + b` with both sides unknown) is most often numeric in
    # small teaching examples, but only when nothing more specific is present.
    numeric = signals.get("number", 0)
    string = signals.get("string", 0)
    array = signals.get("array", 0) + signals.get("iterable", 0) + signals.get("subscript", 0) + signals.get("sized", 0)
    mapping = signals.get("dict", 0)
    add = signals.get("add", 0)
    sized_repeat = signals.get("sized_repeat", 0)

    scores = {
        "string": string + sized_repeat,
        "array": array,
        "dict": mapping,
        "number": numeric + add,
    }
    best = max(scores, key=lambda k: scores[k])
    if scores[best] == 0:
        return None
    # A tie between e.g. "iterable" and "subscript" is still array.
    return best


def _classify_param(name: str, hints: dict, annotation: Any = inspect.Parameter.empty,
                    signals: Optional[Dict[str, int]] = None) -> str:
    """Classify parameter into a type category."""
    annotated = _annotation_type(annotation)
    if annotated:
        return annotated

    n = name.lower().replace("_", "")

    attr = hints.get("attr_accesses", set())

    # Strong signal: .next access → linked list
    if "next" in attr and any(word in n for word in ("head", "node", "curr", "current", "first", "root", "start", "ptr", "n1")):
        return "linked_list"

    # Strong signal: .left or .right access → binary tree
    if ("left" in attr or "right" in attr) and any(word in n for word in ("root", "node", "parent", "tree")):
        return "binary_tree"

    # What the body does with it beats what it's called.
    from_usage = _classify_from_signals(signals or {})
    if from_usage:
        return from_usage

    # Name-based fallback
    if name in _LINKED_LIST_NAMES or name in _LINKED_LIST_NAMES_ZH:
        return "linked_list"
    if (name in _TREE_NAMES and ("left" in attr or "right" in attr)) or name in _TREE_NAMES_ZH:
        return "binary_tree"
    if name in _ARRAY_NAMES or name in _ARRAY_NAMES_ZH:
        return "array"
    if name in _STRING_NAMES or name in _STRING_NAMES_ZH:
        return "string"
    if name in _NUMERIC_NAMES or name in _NUMERIC_NAMES_ZH:
        return "number"

    # Default: try linked list if .next is used anywhere in the function
    if "next" in attr:
        return "linked_list"
    if "left" in attr or "right" in attr:
        return "binary_tree"

    return "unknown"


def _generate_mock(param_name: str, param_type: str) -> Any:
    """Generate a mock value based on classification."""
    if param_type == "linked_list":
        return _make_linked_list()
    if param_type == "binary_tree":
        return _make_binary_tree()
    if param_type == "array":
        return _make_array()
    if param_type == "dict":
        return _make_dict()
    if param_type == "string":
        return "hello"
    if param_type == "number":
        return 5
    if param_type == "bool":
        return True
    return None


def _apply_contextual_string_samples(func_name: str, args: list, classifications: dict, names: list[str]) -> None:
    """Use better samples when a function has multiple string parameters."""
    string_positions = [i for i, name in enumerate(names) if classifications.get(name) == "string"]
    if len(string_positions) < 2:
        return

    lowered = func_name.lower()
    lower_names = [name.lower() for name in names]

    if "minwindow" in lowered or lower_names[:2] == ["s", "t"]:
        samples = ["ADOBECODEBANC", "ABC"]
    else:
        samples = ["hello world", "world"]

    for pos, sample in zip(string_positions, samples):
        args[pos] = sample


# ── Main entry point ────────────────────────────────────────────────────

def _find_function_node(code: str, func_name: str, class_name: str = "") -> Optional[ast.FunctionDef]:
    """Locate the FunctionDef for func_name (optionally inside class_name)."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return None
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == func_name:
            if not class_name:
                return node
            for parent in ast.walk(tree):
                if isinstance(parent, ast.ClassDef) and parent.name == class_name and node in parent.body:
                    return node
    return None


def infer_args(func: Callable, code: str, func_name: str = "") -> Tuple[tuple, dict]:
    """Infer function arguments from signature + code analysis.

    Args:
        func: The callable (from imported user module, possibly a bound method).
        code: The raw user code string (for AST analysis).
        func_name: Original name (needed when `func` is a bound method named
            differently from the source-level def).

    Returns:
        (args_tuple, meta_dict)
        meta_dict contains:
          - classifications: {param_name: type_str}
          - unknown: [param names that could not be inferred and have no default]
          - hints: {...}
    """
    try:
        sig = inspect.signature(func)
    except (ValueError, TypeError):
        return (), {"error": "Cannot inspect signature", "unknown": []}

    source_name = func_name or getattr(func, "__name__", "") or ""
    class_name = ""
    if "." in source_name:
        class_name, _, method = source_name.rpartition(".")
        source_name = method
    func_node = _find_function_node(code, source_name, class_name)

    hints: dict = {"attr_accesses": set(), "has_recursion": False, "subscript_targets": set(), "method_calls": set()}
    if func_node is not None:
        hints = _collect_ast_hints(func_node)

    args = []
    arg_names = []
    classifications = {}
    unknown: List[str] = []
    for name, param in sig.parameters.items():
        # Skip self/cls
        if name in ("self", "cls"):
            continue

        arg_names.append(name)

        # If parameter has a default value, use it
        if param.default is not inspect.Parameter.empty:
            args.append(param.default)
            classifications[name] = "default"
            continue

        signals = _usage_signals(name, func_node) if func_node is not None else {}
        ptype = _classify_param(name, hints, param.annotation, signals)
        classifications[name] = ptype
        if ptype == "unknown":
            unknown.append(name)
        args.append(_generate_mock(name, ptype))

    _apply_contextual_string_samples(source_name, args, classifications, arg_names)

    return tuple(args), {
        "classifications": classifications,
        "unknown": unknown,
        "hints": {k: list(v) if isinstance(v, set) else v for k, v in hints.items()},
    }
