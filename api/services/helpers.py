"""Shared helpers for API routes — code execution, caching, utilities."""

from __future__ import annotations
import ast
import importlib
import importlib.util
import os
import sys
import tempfile
import time
from typing import Optional

# Add project root to path
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, PROJECT_ROOT)

# ── Session Cache ────────────────────────────────────────────────

SESSION_CACHE: dict = {}
SESSION_TTL = 600  # 10 minutes


def cache_put(session_id: str, data: dict):
    SESSION_CACHE[session_id] = {**data, "_ts": time.time()}
    now = time.time()
    expired = [k for k, v in SESSION_CACHE.items() if now - v.get("_ts", 0) > SESSION_TTL]
    for k in expired:
        del SESSION_CACHE[k]


def cache_get(session_id: str) -> dict | None:
    entry = SESSION_CACHE.get(session_id)
    if not entry:
        return None
    if time.time() - entry.get("_ts", 0) > SESSION_TTL:
        del SESSION_CACHE[session_id]
        return None
    return entry


# ── Code Execution ───────────────────────────────────────────────

def write_temp_code(code: str, language: str) -> str:
    """Write code to a temp file and return the path."""
    ext = {"python": ".py", "javascript": ".js", "typescript": ".ts"}.get(language, ".py")
    tmp = tempfile.NamedTemporaryFile(mode="w", suffix=ext, delete=False, encoding="utf-8")
    tmp.write(code)
    tmp.close()
    return tmp.name


SCRIPT_ENTRYPOINT = "__main__"


def extract_func_name(code: str, func_name: str) -> str:
    """Extract the entry function from code if not provided.

    Real code often defines several functions where one calls the others.
    The interesting entry point is the one nobody else calls — when several
    qualify (or none do, e.g. mutual recursion), take the last definition:
    Python convention puts main at the bottom.

    When there is no top-level function at all but there is a class with
    methods (e.g. `class Stack: def push`), the last public method of the
    last class is chosen and returned as `ClassName.method`.
    """
    if func_name:
        return func_name
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return ""
    funcs = [node for node in tree.body if isinstance(node, ast.FunctionDef)]
    if funcs:
        called = set()
        for f in funcs:
            for node in ast.walk(f):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    called.add(node.func.id)
        entries = [f for f in funcs if f.name not in called]
        return (entries or funcs)[-1].name
    classes = [node for node in tree.body if isinstance(node, ast.ClassDef)]
    for cls in reversed(classes):
        methods = [
            m for m in cls.body
            if isinstance(m, ast.FunctionDef) and not m.name.startswith("__")
        ]
        if methods:
            return f"{cls.name}.{methods[-1].name}"
    return ""


def _is_main_guard(node: ast.If) -> bool:
    """`if __name__ == "__main__":` — a run-from-here marker, not program logic."""
    test = node.test
    if not isinstance(test, ast.Compare) or len(test.ops) != 1:
        return False
    if not isinstance(test.ops[0], ast.Eq):
        return False
    sides = [test.left, test.comparators[0]]
    has_name = any(isinstance(s, ast.Name) and s.id == "__name__" for s in sides)
    has_main = any(isinstance(s, ast.Constant) and s.value == "__main__" for s in sides)
    return has_name and has_main


def _is_constant_assign(node: ast.stmt) -> bool:
    """`NAME = <literal>` — a module-level constant, not script logic."""
    if isinstance(node, ast.Assign):
        if len(node.targets) != 1 or not isinstance(node.targets[0], ast.Name):
            return False
        try:
            ast.literal_eval(node.value)
            return True
        except Exception:
            return False
    if isinstance(node, ast.AnnAssign):
        if not isinstance(node.target, ast.Name) or node.value is None:
            return False
        try:
            ast.literal_eval(node.value)
            return True
        except Exception:
            return False
    return False


def has_top_level_executable_code(code: str) -> bool:
    """Return True when submitted code contains script-like top-level statements.

    Module-level constants (`PI = 3.14`, `NUMS = [3, 1, 2]`), imports,
    definitions and a `if __name__ == "__main__":` guard are setup, not the
    program itself: a file that defines functions next to constants should be
    analysed by running one of its functions, not by wrapping the whole file
    into a script that stops after assigning `PI`.
    """
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return False

    passive = (
        ast.Import,
        ast.ImportFrom,
        ast.FunctionDef,
        ast.AsyncFunctionDef,
        ast.ClassDef,
    )
    defs = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
    for node in tree.body:
        if isinstance(node, passive):
            continue
        if _is_constant_assign(node):
            continue
        if isinstance(node, ast.If) and _is_main_guard(node):
            continue
        return True
    # Only definitions/constants at top level. If there are no functions or
    # classes to call, the assignments themselves are the script.
    return not defs


def wrap_script_as_function(code: str, func_name: str = SCRIPT_ENTRYPOINT) -> str:
    """Wrap script-style code into a callable function for the runtime recorder."""
    lines = code.splitlines()
    if not lines:
        return f"def {func_name}():\n    pass\n"

    indented = []
    for line in lines:
        indented.append(f"    {line}" if line.strip() else line)
    return f"def {func_name}():\n" + "\n".join(indented) + "\n"


def normalize_code_entrypoint(code: str, func_name: str) -> tuple[str, str, bool]:
    """Resolve analysis entrypoint.

    If the user did not define/select a function but submitted script-like code,
    wrap the script in __main__() so ordinary snippets can still be analyzed.
    """
    if func_name:
        return code, func_name, False

    if has_top_level_executable_code(code):
        return wrap_script_as_function(code), SCRIPT_ENTRYPOINT, True

    inferred = extract_func_name(code, "")
    return code, inferred, False


def import_code_as_module(code: str, module_name: str = "_user_code"):
    """Import user code as a module. Caller must clean up the temp file."""
    tmp_path = write_temp_code(code, "python")
    spec = importlib.util.spec_from_file_location(module_name, tmp_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ── Timeline Analysis ────────────────────────────────────────────

def compute_control_edges(steps_data: list) -> list:
    """Compute control flow edges from the timeline."""
    edges = []
    stack = []

    for i, step in enumerate(steps_data):
        code = step.get("code", "").rstrip()
        if not code:
            continue

        indent = len(code) - len(code.lstrip())
        code_stripped = code.lstrip()

        while stack and stack[-1][1] >= indent:
            stack.pop()

        if stack:
            parent_idx = stack[-1][0]
            edges.append({"from": parent_idx, "to": step["index"], "type": "control"})

        is_control = False
        for prefix in ("if ", "elif ", "for ", "while ", "try:", "except ", "else:"):
            if code_stripped.startswith(prefix):
                is_control = True
                break

        if is_control:
            stack.append((step["index"], indent))

    return edges


def compute_loop_groups(steps_data: list) -> list:
    """Detect loop iteration groups."""
    if not steps_data:
        return []

    groups = []
    current_line = None
    current_steps = []
    iteration = 0

    for step in steps_data:
        line = step.get("line", 0)
        code = step.get("code", "").lstrip()
        is_loop_header = any(code.startswith(p) for p in ("for ", "while "))

        if line == current_line and not is_loop_header:
            current_steps.append(step["index"])
        else:
            if current_steps and len(current_steps) >= 3:
                groups.append({
                    "line": current_line,
                    "steps": current_steps,
                    "label": f"iteration {iteration}",
                })
                iteration += 1
            elif current_steps:
                iteration = 0
            current_line = line
            current_steps = [step["index"]]

    if current_steps and len(current_steps) >= 3:
        groups.append({
            "line": current_line,
            "steps": current_steps,
            "label": f"iteration {iteration}",
        })

    return groups
