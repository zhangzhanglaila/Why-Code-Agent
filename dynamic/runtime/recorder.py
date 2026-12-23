"""Execution State Recorder — captures variable snapshots at each line.

Unlike tracer.py which records WHERE execution went,
this records WHAT the state looked like at each step.

Output: a timeline of (line, locals_snapshot, diff_from_previous, depth, call_id)
"""

from __future__ import annotations
import ast
import copy
import ctypes
import inspect
import linecache
import sys
import os
import json
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Set, Tuple


@dataclass
class VariableSnapshot:
    """Snapshot of a single variable at a point in time."""
    name: str
    value_repr: str
    value_type: str
    memory_id: int                  # id() — tracks object identity
    is_reference_to: Optional[str] = None  # if points to another tracked var
    container_keys: Optional[List] = None   # shallow keys/indexes for containers
    attrs: Optional[Dict[str, str]] = None  # public attribute values of user objects
    # Public attributes of a user object that point at another user object:
    # {attr_name: id(target)}. Lets the structure view draw real pointers
    # (n1.next → n2) without running the code a second time.
    attr_refs: Optional[Dict[str, int]] = None


@dataclass
class ExecutionStep:
    """One step in the execution timeline."""
    step_index: int
    file_path: str
    line_number: int
    code_line: str
    function_name: str
    variables: Dict[str, VariableSnapshot]
    changed_vars: List[str]         # which vars changed since last step
    new_vars: List[str]             # newly created vars
    removed_vars: List[str]         # vars that went out of scope
    mutated_vars: List[str] = field(default_factory=list)   # same object, value changed (e.g., lst.append)
    rebound_vars: List[str] = field(default_factory=list)   # different object assigned (e.g., x = new_val)
    alias_groups: List[List[str]] = field(default_factory=list)  # [[a, b]] means a and b alias same object
    container_deltas: List[dict] = field(default_factory=list)  # [{var, type, added, removed, updated}]
    depth: int = 0                  # call-stack depth (0 = top-level)
    call_id: int = 0                # which call frame this step belongs to
    indent: int = 0                 # indentation level (spaces)
    block_id: int = 0               # which block scope this step belongs to
    ast_reads: List[str] = field(default_factory=list)   # variables read (AST Load context)
    ast_writes: List[str] = field(default_factory=list)  # variables written (AST Store context)
    ssa_versions: Dict[str, int] = field(default_factory=dict)  # var → SSA version at this step
    # Locals of this frame AFTER the line executed (filled in when the next
    # event of the same frame arrives, or on return). `variables` is the
    # pre-execution snapshot — the line event fires before the line runs —
    # so anything that talks about "what this step did" must use this.
    after_variables: Optional[Dict[str, VariableSnapshot]] = None
    # Value handed back when this step was the frame's return (set on return).
    return_value: Optional[str] = None
    # Pre-execution snapshot, preserved after `variables` is finalized to the
    # post-execution state (see get_timeline).
    before_variables: Optional[Dict[str, VariableSnapshot]] = None
    # Attribute values that changed on a tracked object during this step
    # (e.g. `self.count += x`). Plain dicts: {var, attr, path, old, new}.
    attr_changes: List[dict] = field(default_factory=list)
    # Error raised while this line ran (caught or not): {type, message}.
    raised_error: Optional[dict] = None
    # For one-line compound statements (`while i < n: i += 1`,
    # `for i in range(n): s += i`) that fire several line events on the same
    # source line: one entry per follow-up pass, each
    # {changed: [var], after: {var: repr}}.
    line_runs: List[dict] = field(default_factory=list)

    @property
    def state_after(self) -> Dict[str, VariableSnapshot]:
        """Post-execution locals; falls back to the pre-state when the frame
        ended without another event (e.g. an exception unwound it)."""
        return self.after_variables if self.after_variables is not None else self.variables


@dataclass
class ExecutionTimeline:
    """Complete execution timeline with variable states."""
    steps: List[ExecutionStep]
    target_files: Set[str]
    block_meta: Dict[int, dict] = field(default_factory=dict)  # block_id → {parent, indent, condition_step}
    call_events: List[CallEvent] = field(default_factory=list)
    parameter_bindings: List[ParameterBinding] = field(default_factory=list)
    return_bindings: List[ReturnBinding] = field(default_factory=list)
    frame_contexts: Dict[int, FrameContext] = field(default_factory=dict)  # call_id → FrameContext
    data_dependencies: List[DataDependency] = field(default_factory=list)  # RAW edges
    # What went wrong when the recorded function raised (filled by
    # record_function). Plain dict: {type, message, line, step}.
    error: Optional[dict] = None
    # Why recording stopped early: None, 'steps' or 'time' (runaway loops).
    limit_reason: Optional[str] = None
    # The call the timeline recorded: entry name, actual argument values,
    # and how each argument was chosen (default/inferred/override).
    entry_name: str = ""
    call_args: Dict[str, Any] = field(default_factory=dict)
    arg_kinds: Dict[str, str] = field(default_factory=dict)
    arg_sources: Dict[str, str] = field(default_factory=dict)

    def get_variable_history(self, var_name: str, call_id: Optional[int] = None) -> List[Tuple[int, Any]]:
        """Get the history of a variable across all steps (post-step values).

        Pass `call_id` to stay inside one call frame. Recursive functions
        reuse the same variable names in every frame; mixing frames turns
        `n`: 5→4→3→2→1→2→3→4→5 into a fake "change history"."""
        history = []
        for step in self.steps:
            if call_id is not None and step.call_id != call_id:
                continue
            after = step.state_after
            if var_name in after:
                history.append((step.step_index, after[var_name]))
        return history

    def get_step(self, index: int) -> Optional[ExecutionStep]:
        if 0 <= index < len(self.steps):
            return self.steps[index]
        return None

    def summary(self) -> dict:
        all_vars = set()
        for step in self.steps:
            all_vars.update(step.variables.keys())
        return {
            "total_steps": len(self.steps),
            "files_traced": list(self.target_files),
            "variables_tracked": list(all_vars),
        }

    def get_block_structure(self) -> dict:
        """Return block structure: block_id → {parent, indent, condition_step, children}."""
        blocks: dict = {}
        for step in self.steps:
            bid = step.block_id
            if bid not in blocks:
                blocks[bid] = {
                    'id': bid,
                    'indent': step.indent,
                    'steps': [],
                    'first_line': step.line_number,
                    'last_line': step.line_number,
                }
            blocks[bid]['steps'].append(step.step_index)
            blocks[bid]['last_line'] = step.line_number
        return blocks

    def backward_slice(self, target_step: int, target_var: str = '') -> dict:
        """Dynamic backward slicing: trace from a target step back to root causes.

        Follows:
          1. Data dependencies (RAW edges) — variable-level
          2. Control dependencies (block_meta condition_step) — block-level
          3. Cross-function: parameter bindings and return bindings

        Returns: {slice_steps, slice_edges, root_causes, depth_map}
        """
        # Build lookup structures
        # data_dep_lookup[(target_step, var)] = [DataDependency, ...]
        data_dep_lookup: Dict[Tuple[int, str], list] = {}
        for dd in self.data_dependencies:
            key = (dd.target_step, dd.variable)
            data_dep_lookup.setdefault(key, []).append(dd)

        # control_lookup[block_id] = condition_step
        control_lookup: Dict[int, int] = {}
        for bid, meta in self.block_meta.items():
            cond = meta.get('condition_step', -1)
            if cond >= 0:
                control_lookup[bid] = cond

        # step_index → block_id
        step_to_block: Dict[int, int] = {}
        for step in self.steps:
            step_to_block[step.step_index] = step.block_id

        # parameter_bindings: callee_param → (caller_var, caller_step, call_id)
        param_lookup: Dict[str, list] = {}
        for pb in self.parameter_bindings:
            param_lookup.setdefault(pb.callee_param, []).append(pb)

        # return_bindings: call_id → (caller_step, assigned_to)
        return_lookup: Dict[int, list] = {}
        for rb in self.return_bindings:
            return_lookup.setdefault(rb.call_id, []).append(rb)

        # BFS/DFS backward through the dependency graph
        visited_steps: Set[int] = set()
        visited_edges: List[dict] = []
        root_causes: List[int] = []
        depth_map: Dict[int, int] = {}  # step → distance from target

        # Queue: (step_index, variable, depth)
        queue = [(target_step, target_var, 0)]

        while queue:
            step_idx, var, depth = queue.pop(0)  # BFS
            if step_idx in visited_steps:
                continue
            visited_steps.add(step_idx)
            depth_map[step_idx] = depth

            step = self.steps[step_idx] if 0 <= step_idx < len(self.steps) else None
            if not step:
                continue

            # 1. Data dependencies: follow RAW edges backward
            if var:
                key = (step_idx, var)
                deps = data_dep_lookup.get(key, [])
                for dd in deps:
                    visited_edges.append({
                        'from': dd.source_step,
                        'to': dd.target_step,
                        'var': dd.variable,
                        'type': 'data',
                        'source_version': dd.source_version,
                        'target_version': dd.target_version,
                    })
                    if dd.source_step not in visited_steps:
                        queue.append((dd.source_step, dd.variable, depth + 1))

                # Also check all vars read at this step
                for read_var in step.ast_reads:
                    if read_var == var:
                        continue
                    read_key = (step_idx, read_var)
                    for dd in data_dep_lookup.get(read_key, []):
                        visited_edges.append({
                            'from': dd.source_step,
                            'to': dd.target_step,
                            'var': dd.variable,
                            'type': 'data',
                            'source_version': dd.source_version,
                            'target_version': dd.target_version,
                        })
                        if dd.source_step not in visited_steps:
                            queue.append((dd.source_step, dd.variable, depth + 1))

            # 2. Control dependencies: follow block condition backward
            block_id = step_to_block.get(step_idx, 0)
            if block_id in control_lookup:
                cond_step = control_lookup[block_id]
                if cond_step not in visited_steps:
                    visited_edges.append({
                        'from': cond_step,
                        'to': step_idx,
                        'var': '',
                        'type': 'control',
                    })
                    queue.append((cond_step, '', depth + 1))

            # 3. Cross-function: if this step reads a parameter, follow to caller
            for read_var in step.ast_reads:
                bindings = param_lookup.get(read_var, [])
                for pb in bindings:
                    if pb.caller_step not in visited_steps:
                        visited_edges.append({
                            'from': pb.caller_step,
                            'to': step_idx,
                            'var': pb.caller_var,
                            'type': 'parameter',
                        })
                        queue.append((pb.caller_step, pb.caller_var, depth + 1))

            # 4. If this step has no incoming data deps and no control dep, it's a root cause
            has_incoming = False
            for dd in self.data_dependencies:
                if dd.target_step == step_idx:
                    has_incoming = True
                    break
            if not has_incoming and block_id not in control_lookup:
                root_causes.append(step_idx)

        return {
            'slice_steps': sorted(visited_steps),
            'slice_edges': visited_edges,
            'root_causes': root_causes,
            'depth_map': depth_map,
        }


@dataclass
class CallEvent:
    """A function call or return event."""
    call_id: int
    parent_call_id: Optional[int]       # call_id of the caller frame
    function_name: str
    caller_step: int                    # step index of the call site
    callee_first_step: Optional[int]    # first step inside callee
    args: Dict[str, dict]               # {param_name: {value, type, memory_id}}
    start_line: int
    end_line: Optional[int] = None
    depth: int = 0
    return_value: Optional[dict] = None  # {value, type, memory_id}
    return_step: Optional[int] = None


@dataclass
class FrameContext:
    """Semantic stack frame — tracks per-call variable versions."""
    call_id: int
    function_name: str
    file_path: str
    local_versions: Dict[str, int] = field(default_factory=dict)  # var → version count
    entry_step: int = 0
    exit_step: Optional[int] = None
    parent_call_id: Optional[int] = None


@dataclass
class ParameterBinding:
    """Links a caller argument to a callee parameter."""
    call_id: int
    caller_var: str
    callee_param: str
    caller_memory_id: int
    callee_memory_id: int
    is_alias: bool              # True if same object (shared mutation risk)
    caller_step: int


@dataclass
class ReturnBinding:
    """Links a callee return value to a caller variable."""
    call_id: int
    return_step: int
    caller_step: int            # step where caller captures return
    return_memory_id: int
    assigned_to: Optional[str]  # caller variable name


@dataclass
class DataDependency:
    """A read-after-write (RAW) data dependency edge."""
    source_step: int        # step that wrote the value
    target_step: int        # step that read the value
    variable: str           # variable name
    source_version: int     # SSA version at write
    target_version: int     # SSA version at read (same or next)
    dependency_type: str = "read-after-write"


def _safe_repr(val: Any, max_len: int = 200) -> str:
    """Safe string representation of any value.

    Default object reprs embed the memory address (`<Node object at 0x7f...>`)
    which is noise on screen and changes every run. Strip it.
    """
    try:
        r = repr(val)
        if " object at 0x" in r:
            r = r.split(" object at 0x", 1)[0] + " object>"
            # Drop the module prefix (<_user_code.Node object> → <Node object>)
            if r.startswith('<') and '.' in r.split(' ')[0]:
                r = '<' + r[1:].split(' object>')[0].rsplit('.', 1)[-1] + ' object>'
        if len(r) > max_len:
            r = r[:max_len] + "..."
        return r
    except Exception:
        return f"<{type(val).__name__}>"


def _safe_type(val: Any) -> str:
    try:
        return type(val).__name__
    except Exception:
        return "unknown"


def _object_attrs(val: Any, max_attrs: int = 12, max_len: int = 60) -> Optional[Dict[str, str]]:
    """Public instance attributes of a plain user object: {name: repr}.

    `self.count += x` and `n1.next = n2` never change the local `self`/`n1`
    snapshot (same object, same repr), so without attribute snapshots the
    timeline would claim nothing changed. Only `__dict__` is read (never
    properties), and builtin/module/type objects are skipped.
    """
    try:
        if isinstance(val, (type, type(None), bool, int, float, str, bytes, list, dict, set, tuple,
                            frozenset, range, slice, complex, bytearray)):
            return None
        import types
        if isinstance(val, (types.ModuleType, types.FunctionType, types.BuiltinFunctionType,
                            types.MethodType, types.BuiltinMethodType)):
            return None
        d = getattr(val, "__dict__", None)
        if not isinstance(d, dict):
            return None
        attrs: Dict[str, str] = {}
        for i, (k, v) in enumerate(d.items()):
            if i >= max_attrs:
                break
            if str(k).startswith("_"):
                continue
            attrs[str(k)] = _safe_repr(v, max_len)
        return attrs or None
    except Exception:
        return None


def _object_refs(val: Any, max_attrs: int = 12) -> Optional[Dict[str, int]]:
    """Public attributes of a user object that hold another user object.

    Returns {attr_name: id(target)} for attributes whose value has a
    `__dict__` (another node/record). Builtin values and None are covered by
    `_object_attrs`' reprs instead.
    """
    try:
        if isinstance(val, (type, type(None), bool, int, float, str, bytes, list, dict, set, tuple,
                            frozenset, range, slice, complex, bytearray)):
            return None
        import types
        if isinstance(val, (types.ModuleType, types.FunctionType, types.BuiltinFunctionType,
                            types.MethodType, types.BuiltinMethodType)):
            return None
        d = getattr(val, "__dict__", None)
        if not isinstance(d, dict):
            return None
        refs: Dict[str, int] = {}
        for i, (k, v) in enumerate(d.items()):
            if i >= max_attrs:
                break
            if str(k).startswith("_"):
                continue
            if v is None or isinstance(v, (bool, int, float, str, bytes, list, dict, set, tuple)):
                continue
            if callable(v) and not isinstance(v, type):
                continue
            if hasattr(v, "__dict__"):
                refs[str(k)] = id(v)
        return refs or None
    except Exception:
        return None


# Frames the interpreter creates for comprehensions/generator expressions are
# implementation detail — they run on the same source line as the outer
# statement and would otherwise add duplicate steps with `.0` locals.
_SYNTHETIC_FRAMES = frozenset({"<listcomp>", "<dictcomp>", "<setcomp>", "<genexpr>"})

# Cap on per-pass records kept for a folded one-line loop step.
_MAX_LINE_RUNS = 20


def _container_keys(val: Any) -> Optional[list]:
    """Shallow snapshot of container contents for delta tracking."""
    try:
        if isinstance(val, list):
            return list(range(len(val)))
        if isinstance(val, dict):
            return list(val.keys())
        if isinstance(val, set):
            return list(val)
    except Exception:
        pass
    return None


# Python builtins that should not be treated as variable reads
_BUILTIN_NAMES = frozenset({
    'range', 'len', 'int', 'str', 'float', 'list', 'dict', 'set',
    'tuple', 'bool', 'type', 'isinstance', 'enumerate', 'zip', 'map',
    'filter', 'sorted', 'sum', 'min', 'max', 'abs', 'print', 'repr',
    'round', 'any', 'all', 'next', 'iter', 'open', 'input', 'super',
    'True', 'False', 'None', 'self', 'cls',
})


def _extract_reads_writes(code_line: str) -> Dict[str, List[str]]:
    """Parse a single code line with AST to extract variable reads and writes.

    Returns {"reads": [...], "writes": [...]}.
    Reads are variables in Load context; writes are variables in Store context.
    Handles: assignment, augmented assignment, for-loop target, with-as, etc.
    """
    import re
    reads: List[str] = []
    writes: List[str] = []
    stripped = code_line.strip()

    # For/while/with headers can't be parsed alone (need body) — use regex fallback
    for_match = re.match(r'for\s+(\w+)\s+in\s+(.+):', stripped)
    if for_match:
        target = for_match.group(1)
        iterable = for_match.group(2)
        if target not in _BUILTIN_NAMES:
            writes.append(target)
        # Extract variable names from iterable expression
        for token in re.findall(r'\b([a-zA-Z_]\w*)\b', iterable):
            if token not in _BUILTIN_NAMES and token != target:
                reads.append(token)
        return {"reads": reads, "writes": writes}

    with_match = re.match(r'with\s+.+\s+as\s+(\w+):', stripped)
    if with_match:
        target = with_match.group(1)
        if target not in _BUILTIN_NAMES:
            writes.append(target)
        return {"reads": reads, "writes": writes}

    try:
        tree = ast.parse(stripped)
    except SyntaxError:
        return {"reads": reads, "writes": writes}

    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Load):
                if node.id not in _BUILTIN_NAMES:
                    reads.append(node.id)
            elif isinstance(node.ctx, ast.Store):
                if node.id not in _BUILTIN_NAMES:
                    writes.append(node.id)
        # Handle augmented assignment: x += 1 → x is both read and written
        elif isinstance(node, ast.AugAssign):
            if isinstance(node.target, ast.Name):
                name = node.target.id
                if name not in _BUILTIN_NAMES:
                    writes.append(name)
                    reads.append(name)  # augmented reads before writing

    # Deduplicate while preserving order
    seen_r: set = set()
    unique_reads = []
    for r in reads:
        if r not in seen_r:
            seen_r.add(r)
            unique_reads.append(r)
    seen_w: set = set()
    unique_writes = []
    for w in writes:
        if w not in seen_w:
            seen_w.add(w)
            unique_writes.append(w)

    return {"reads": unique_reads, "writes": unique_writes}


class StateRecorder:
    """Records variable state at every executed line.

    Usage:
        recorder = StateRecorder()
        recorder.start()
        some_function(args)
        recorder.stop()
        timeline = recorder.get_timeline()
    """

    SKIP_TYPES = (type(None), bool, int, float, str, bytes, type, type(...))

    def __init__(
        self,
        target_files: Optional[Set[str]] = None,
        track_types: Optional[Set[str]] = None,
        max_value_len: int = 200,
        skip_private: bool = True,
        max_steps: Optional[int] = None,
        time_limit: Optional[float] = None,
    ):
        self.target_files = target_files
        self.track_types = track_types  # e.g. {"list", "dict", "MyClass"}
        self.max_value_len = max_value_len
        self.skip_private = skip_private
        # Runaway protection: stop recording (and abort the call) when a
        # submission would produce more steps than anyone can replay, or run
        # longer than a page load can wait.
        self.max_steps = max_steps
        self.time_limit = time_limit
        self._limit_reason: Optional[str] = None
        self._deadline: Optional[float] = None
        self._last_step: ExecutionStep | None = None

        self._steps: List[ExecutionStep] = []
        # Per-frame state: line events fire BEFORE a line runs, so a diff
        # between consecutive snapshots belongs to the previous step of the
        # same frame — never to the event that observed it.
        self._frame_prev_locals: Dict[int, Dict[str, VariableSnapshot]] = {}  # call_id → locals at last event
        self._frame_last_step: Dict[int, ExecutionStep] = {}  # call_id → last step created in this frame
        self._step_index = 0
        self._active = False
        self._depth = 0
        self._call_counter = 0
        self._call_stack: List[int] = []  # stack of call_ids

        # Interprocedural tracking
        self._call_events: List[CallEvent] = []
        self._frame_contexts: Dict[int, FrameContext] = {}
        self._parameter_bindings: List[ParameterBinding] = []
        self._return_bindings: List[ReturnBinding] = []
        self._frame_to_call_id: Dict[int, int] = {}  # id(frame) → call_id
        self._pending_return: Dict[int, dict] = {}    # call_id → return value info
        self._caller_snapshots: Dict[int, Dict[str, VariableSnapshot]] = {}  # call_id → caller locals at call site

        # Block scope tracking (indent-based)
        self._block_counter: int = 0            # unique block ID generator
        self._block_stack: List[tuple] = [(0, 0)]  # (block_id, indent) stack
        self._block_meta: Dict[int, dict] = {}  # block_id → {parent, indent, condition_step}
        self._block_conditions: Dict[int, int] = {}  # block_id → condition_step
        self._indent_first_line: Dict[int, int] = {}  # indent → first line_no at this indent
        self._indent_block_id: Dict[int, int] = {}   # indent → block_id
        self._last_loop_indent: int = -1        # indent of last for/while line
        self._pending_condition_step: int = -1  # step index of pending condition
        self._pending_condition_indent: int = -1  # indent of pending condition
        self._prev_indent: int = 0              # indent of previous step

        # Data dependency tracking (SSA versioning + RAW edges)
        self._data_dependencies: List[DataDependency] = []
        self._last_write_by_var: Dict[Tuple[int, str], dict] = {}  # (call_id, var) → {step, version}

    def start(self) -> None:
        self._active = True
        self._steps = []
        self._frame_prev_locals = {}
        self._frame_last_step = {}
        self._step_index = 0
        self._depth = 0
        self._call_counter = 0
        self._call_stack = []
        self._call_events = []
        self._frame_contexts = {}
        self._parameter_bindings = []
        self._return_bindings = []
        self._frame_to_call_id = {}
        self._pending_return = {}
        self._caller_snapshots = {}
        self._block_counter = 0
        self._block_stack = [(0, 0)]
        self._block_meta = {}
        self._block_conditions = {}
        self._indent_first_line = {}
        self._indent_block_id = {}
        self._last_loop_indent = -1
        self._pending_condition_step = -1
        self._pending_condition_indent = -1
        self._prev_indent = 0
        self._data_dependencies = []
        self._last_write_by_var = {}
        self._limit_reason = None
        self._deadline = (time.monotonic() + self.time_limit) if self.time_limit else None
        self._last_step = None
        sys.settrace(self._trace)

    def stop(self) -> None:
        self._active = False
        sys.settrace(None)

    def get_timeline(self) -> ExecutionTimeline:
        # Finalize snapshots: every step exposes its POST-execution locals in
        # `variables`, so `step.variables[changed_var]` is the new value and
        # diffing consecutive steps equals the step's own changed_vars.
        # Pre-execution state stays available as `before_variables`.
        for step in self._steps:
            if step.after_variables is not None and step.before_variables is None:
                step.before_variables = step.variables
                step.variables = dict(step.after_variables)
        return ExecutionTimeline(
            steps=list(self._steps),
            target_files=self.target_files or set(),
            block_meta=dict(self._block_meta),
            call_events=list(self._call_events),
            parameter_bindings=list(self._parameter_bindings),
            return_bindings=list(self._return_bindings),
            frame_contexts=dict(self._frame_contexts),
            data_dependencies=list(self._data_dependencies),
            limit_reason=self._limit_reason,
        )

    def _should_trace(self, file_path: str) -> bool:
        # Never trace the recorder itself — its internal state changes
        # (e.g. stop()) are not part of the analyzed execution.
        if file_path == os.path.abspath(__file__):
            return False
        if self.target_files is None:
            return not any(skip in file_path for skip in [
                "site-packages", "lib/python", "<frozen>", "__pycache__"
            ])
        return file_path in self.target_files

    def _trace(self, frame, event, arg):
        # Once a limit fired, keep aborting: a bare `except:` in the user's
        # code may swallow the first raise, and the loop must not resume.
        if self._limit_reason is not None:
            raise _RecordingLimitReached(self._limit_reason)
        if not self._active:
            return None

        if self._deadline is not None and time.monotonic() > self._deadline:
            self._limit_reason = 'time'
            raise _RecordingLimitReached('time')

        file_path = os.path.abspath(frame.f_code.co_filename)
        if not self._should_trace(file_path):
            return None
        # Comprehension/generator frames run on the same source line as the
        # enclosing statement; recording them duplicates that step and leaks
        # interpreter-internal `.0` locals into the replay.
        if frame.f_code.co_name in _SYNTHETIC_FRAMES:
            return None

        if event == "call":
            self._handle_call(frame, file_path)
            return self._trace
        elif event == "return":
            self._handle_return(frame, file_path, arg)
        elif event == "line":
            self._record_state(frame, file_path)
        elif event == "exception":
            self._handle_exception(frame, arg)
            self._record_state(frame, file_path)

        return self._trace

    def _handle_exception(self, frame, arg) -> None:
        """Remember which step raised: `arg` is (type, value, traceback).

        A caught `try: return a / b` line looks like a plain return in the
        timeline without this — the replay would say "返回 …" for a line that
        actually blew up, then jump to `except`.
        """
        try:
            exc_type, exc_value, tb = arg
        except Exception:
            return
        call_id = self._frame_to_call_id.get(id(frame), self._call_stack[-1] if self._call_stack else 0)
        step = self._frame_last_step.get(call_id)
        if step is None:
            return
        try:
            msg = str(exc_value)
        except Exception:
            msg = ""
        err = {"type": getattr(exc_type, "__name__", str(exc_type)), "message": msg}
        if step.raised_error is None:
            step.raised_error = err
        elif step.raised_error.get("type") != err["type"]:
            # The first exception is the interesting one; a later one on the
            # same line (e.g. in a handler) is appended with its type.
            step.raised_error = err

    def _handle_call(self, frame, file_path: str) -> None:
        """Process a function call event — capture args, create frame context."""
        self._depth += 1
        self._call_counter += 1
        call_id = self._call_counter
        parent_call_id = self._call_stack[-1] if self._call_stack else None
        self._call_stack.append(call_id)
        self._frame_to_call_id[id(frame)] = call_id

        func_name = frame.f_code.co_name
        line_no = frame.f_lineno

        # Capture callee parameters from frame.f_locals
        callee_args: Dict[str, dict] = {}
        for name, val in frame.f_locals.items():
            if name.startswith('_'):
                continue
            callee_args[name] = {
                'value': _safe_repr(val, self.max_value_len),
                'type': _safe_type(val),
                'memory_id': id(val),
            }

        # Build parameter bindings by matching with caller's locals
        # Read caller's frame from f_back (the frame that called us)
        caller_frame = frame.f_back
        caller_locals_snapshot: Dict[str, VariableSnapshot] = {}
        if caller_frame:
            for name, val in caller_frame.f_locals.items():
                if name.startswith('_') or callable(val) and not isinstance(val, type):
                    continue
                if isinstance(val, type):
                    continue
                caller_locals_snapshot[name] = VariableSnapshot(
                    name=name,
                    value_repr=_safe_repr(val, self.max_value_len),
                    value_type=_safe_type(val),
                    memory_id=id(val),
                )

        for param_name, param_info in callee_args.items():
            param_mem_id = param_info['memory_id']
            for caller_var, caller_snap in caller_locals_snapshot.items():
                if caller_snap.memory_id == param_mem_id:
                    self._parameter_bindings.append(ParameterBinding(
                        call_id=call_id,
                        caller_var=caller_var,
                        callee_param=param_name,
                        caller_memory_id=caller_snap.memory_id,
                        callee_memory_id=param_mem_id,
                        is_alias=True,
                        caller_step=self._step_index - 1,
                    ))
                    break

        # Create call event
        call_event = CallEvent(
            call_id=call_id,
            parent_call_id=parent_call_id,
            function_name=func_name,
            caller_step=self._step_index - 1,
            callee_first_step=self._step_index,
            args=callee_args,
            start_line=line_no,
            depth=self._depth,
        )
        self._call_events.append(call_event)

        # Create frame context
        self._frame_contexts[call_id] = FrameContext(
            call_id=call_id,
            function_name=func_name,
            file_path=file_path,
            entry_step=self._step_index,
            parent_call_id=parent_call_id,
        )

        # Store caller snapshot for return binding
        self._caller_snapshots[call_id] = dict(caller_locals_snapshot)

        # Record the first state inside the callee
        self._record_state(frame, file_path)

    def _handle_return(self, frame, file_path: str, return_val) -> None:
        """Process a return event — capture return value, build return binding."""
        self._record_state(frame, file_path)

        call_id = self._call_stack[-1] if self._call_stack else 0

        # Capture return value
        ret_info = {
            'value': _safe_repr(return_val, self.max_value_len),
            'type': _safe_type(return_val),
            'memory_id': id(return_val),
        }

        # Close out this frame's last step: its post-execution state and the
        # value it hands back. Implicit returns (falling off the end) never
        # hit the duplicate-line branch, so fill the after-state here if needed.
        last_step = self._frame_last_step.get(call_id)
        if last_step is not None:
            if last_step.after_variables is None:
                last_step.after_variables = last_step.variables
            last_step.return_value = ret_info['value']

        # Store pending return — will be matched when caller resumes
        self._pending_return[call_id] = {
            'return_step': self._step_index,
            'memory_id': id(return_val),
        }

        # Create return binding (assigned_to filled in later by _match_pending_returns)
        self._return_bindings.append(ReturnBinding(
            call_id=call_id,
            return_step=self._step_index,
            caller_step=self._step_index,
            return_memory_id=id(return_val),
            assigned_to=None,
        ))

        # Update call event with return info
        for evt in reversed(self._call_events):
            if evt.call_id == call_id:
                evt.return_value = ret_info
                evt.return_step = self._step_index
                evt.end_line = frame.f_lineno
                break

        # Close frame context
        if call_id in self._frame_contexts:
            self._frame_contexts[call_id].exit_step = self._step_index

        # Cleanup
        self._caller_snapshots.pop(call_id, None)
        self._frame_prev_locals.pop(call_id, None)
        self._frame_last_step.pop(call_id, None)
        self._depth = max(0, self._depth - 1)
        if self._call_stack:
            self._call_stack.pop()

    @staticmethod
    def _fold_same_line_pass(step: ExecutionStep,
                             pre: Dict[str, VariableSnapshot],
                             now: Dict[str, VariableSnapshot]) -> None:
        """Append what one same-line pass changed (relative to `pre`)."""
        run_changed: List[str] = []
        for name, snap in now.items():
            old = pre.get(name)
            if old is None:
                run_changed.append(name)
            elif (old.value_repr != snap.value_repr
                  or old.memory_id != snap.memory_id
                  or old.attrs != snap.attrs):
                run_changed.append(name)
        for name in pre:
            if name not in now:
                run_changed.append(name)
        if run_changed and len(step.line_runs) < _MAX_LINE_RUNS:
            step.line_runs.append({
                "changed": run_changed,
                "after": {k: now[k].value_repr for k in run_changed if k in now},
            })

    def _record_state(self, frame, file_path: str) -> None:
        line_no = frame.f_lineno
        func_name = frame.f_code.co_name

        # Read code line (raw for indent, stripped for display)
        # Use linecache as primary source — works for <string>, deleted files, and normal files
        code_line = ""
        indent = 0
        raw_line = linecache.getline(file_path, line_no)
        if raw_line:
            code_line = raw_line.strip()
            indent = len(raw_line) - len(raw_line.lstrip())
        else:
            # Fallback: direct file read
            try:
                with open(file_path, "r", encoding="utf-8") as f:
                    lines = f.readlines()
                if 1 <= line_no <= len(lines):
                    raw_line = lines[line_no - 1]
                    code_line = raw_line.strip()
                    indent = len(raw_line) - len(raw_line.lstrip())
            except Exception:
                pass

        # Skip function/method definition lines — they are not execution steps
        if code_line.startswith("def ") or code_line.startswith("async def "):
            return

        # Resolve this frame's call id up front — per-frame diffing is keyed by it
        current_call_id = self._frame_to_call_id.get(id(frame), self._call_stack[-1] if self._call_stack else 0)

        # Step cap: a recorded run beyond this many lines is not replayable
        # anyway — stop and report the truncation instead of hanging.
        if self.max_steps is not None and self._step_index >= self.max_steps:
            self._limit_reason = 'steps'
            raise _RecordingLimitReached('steps')

        # Capture locals
        current_snapshots: Dict[str, VariableSnapshot] = {}
        try:
            for name, val in frame.f_locals.items():
                if self.skip_private and name.startswith("_"):
                    continue
                if callable(val) and not isinstance(val, type):
                    continue
                if isinstance(val, type):
                    continue

                current_snapshots[name] = VariableSnapshot(
                    name=name,
                    value_repr=_safe_repr(val, self.max_value_len),
                    value_type=_safe_type(val),
                    memory_id=id(val),
                    container_keys=_container_keys(val),
                    attrs=_object_attrs(val),
                    attr_refs=_object_refs(val),
                )
        except Exception:
            pass

        # Skip duplicate consecutive steps (same line + same depth — return double-fire).
        # The observed state still advances, so the per-frame snapshot must be updated
        # even though no step is recorded. call_id must match too: when a callee
        # returns, the caller's call line is recorded again as the step that
        # carries the return value — that is a real step, not a duplicate.
        if self._steps:
            prev = self._steps[-1]
            if (prev.line_number == line_no and prev.depth == self._depth
                    and prev.function_name == func_name and prev.call_id == current_call_id):
                # One-line compound statements (`while i < n: i += 1`,
                # `for i in range(n): s += i`, `if x > 3: return "big"`) fire
                # one line event per pass on the same source line. Fold them
                # into the first step, but remember each pass so the step can
                # say what the inline body did. `_frame_prev_locals` stays at
                # the pre-line state: the next event on another line diffs
                # against it and attaches the line's whole net effect.
                prev_obs = self._frame_prev_locals.get(current_call_id) or {}
                self._fold_same_line_pass(prev, prev_obs, current_snapshots)
                # The line just finished (e.g. a return event re-fires the
                # return line, or the inline loop body ran a pass) — record
                # its post-execution state.
                prev.after_variables = current_snapshots
                return

        # ── Block scope tracking via indent ──
        is_condition = code_line.startswith(('if ', 'elif ', 'while ', 'for '))
        prev_indent = self._prev_indent

        # Is this a loop back-edge? (for/while line at shallower indent about to re-enter body)
        is_loop_header = is_condition and code_line.startswith(('for ', 'while '))
        is_loop_reentry = is_loop_header and indent < prev_indent

        if indent > prev_indent:
            # Entering a deeper indent
            is_loop_body = prev_indent == self._last_loop_indent
            first_line = self._indent_first_line.get(indent)

            if is_loop_body and first_line is not None and line_no >= first_line:
                # Re-entering loop body
                current_block_id = self._indent_block_id[indent]
                self._block_stack.append((current_block_id, indent))
            else:
                # Genuinely new block
                self._block_counter += 1
                current_block_id = self._block_counter
                parent_id = self._block_stack[-1][0]
                # Use pending condition if it controls this indent level
                cond_step = -1
                if hasattr(self, '_pending_condition_step') and indent > self._pending_condition_indent:
                    cond_step = self._pending_condition_step
                self._block_meta[current_block_id] = {
                    'parent': parent_id,
                    'indent': indent,
                    'condition_step': cond_step,
                }
                self._indent_first_line[indent] = line_no
                self._indent_block_id[indent] = current_block_id
                self._block_stack.append((current_block_id, indent))
        elif indent < prev_indent:
            # Leaving block(s) — pop stack, clear deeper indent tracking
            while len(self._block_stack) > 1 and self._block_stack[-1][1] > indent:
                popped_indent = self._block_stack[-1][1]
                self._block_stack.pop()
                # Clear tracking unless this is a loop back-edge
                if not is_loop_reentry:
                    self._indent_first_line.pop(popped_indent, None)
                    self._indent_block_id.pop(popped_indent, None)
            current_block_id = self._indent_block_id.get(indent, 0)
        else:
            # Same indent — stay in current block
            current_block_id = self._indent_block_id.get(indent, 0)

        # Track loop headers
        if is_loop_header:
            self._last_loop_indent = indent
        elif is_condition:
            # Non-loop condition (if/elif) — reset loop tracking
            self._last_loop_indent = -1

        # Track condition lines — the condition controls the NEXT deeper block
        # Store condition_step keyed by the indent it controls (indent + 1 level)
        if is_condition:
            # This condition will control blocks at deeper indents
            # Store as pending condition for the next indent level
            self._pending_condition_step = self._step_index
            self._pending_condition_indent = indent

        self._prev_indent = indent

        # ── Diff against the previous snapshot of THIS frame ──
        # sys.settrace line events fire before the line executes, so the change
        # between the previous snapshot and this one was produced by the line
        # recorded just before — attach it to that step, not to this event.
        prev_snapshots = self._frame_prev_locals.get(current_call_id)
        target_step = self._frame_last_step.get(current_call_id)

        if prev_snapshots is None:
            changed: List[str] = []
            mutated: List[str] = []
            rebound: List[str] = []
            new_vars: List[str] = []
            removed_vars: List[str] = []
            attr_changes: List[dict] = []
        else:
            # Iterate the snapshot dicts (f_locals order), never set algebra —
            # set-difference lists would order names by string hash, which is
            # randomized per process and makes the timeline nondeterministic.
            changed = []
            mutated = []
            rebound = []
            attr_changes = []
            for name, new in current_snapshots.items():
                old = prev_snapshots.get(name)
                if old is None:
                    continue
                if old.value_repr != new.value_repr or old.memory_id != new.memory_id:
                    changed.append(name)
                    if old.memory_id == new.memory_id:
                        # Same object, value changed → mutation (e.g., lst.append, dict[key] = val)
                        mutated.append(name)
                    else:
                        # Different object → rebind (e.g., x = new_value)
                        rebound.append(name)
                elif old.attrs != new.attrs:
                    # Same object, same repr, but one of its attributes moved:
                    # `self.count += x`, `n1.next = n2`. Report the attribute
                    # diff so "what changed" is not silently empty.
                    old_attrs = old.attrs or {}
                    new_attrs = new.attrs or {}
                    for attr in new_attrs:
                        if attr not in old_attrs:
                            attr_changes.append({
                                "var": name, "attr": attr, "path": f"{name}.{attr}",
                                "old": None, "new": new_attrs[attr],
                            })
                        elif old_attrs[attr] != new_attrs[attr]:
                            attr_changes.append({
                                "var": name, "attr": attr, "path": f"{name}.{attr}",
                                "old": old_attrs[attr], "new": new_attrs[attr],
                            })
                    for attr in old_attrs:
                        if attr not in new_attrs:
                            attr_changes.append({
                                "var": name, "attr": attr, "path": f"{name}.{attr}",
                                "old": old_attrs[attr], "new": None,
                            })

            new_vars = [name for name in current_snapshots if name not in prev_snapshots]
            removed_vars = [name for name in prev_snapshots if name not in current_snapshots]

        # Match pending return values with the caller's new variables
        if self._pending_return and new_vars:
            matched_call_ids = []
            for pending_call_id, pending_info in self._pending_return.items():
                ret_mem_id = pending_info['memory_id']
                for var_name in new_vars:
                    var_snap = current_snapshots.get(var_name)
                    if var_snap and var_snap.memory_id == ret_mem_id:
                        # Found the assignment — update the return binding
                        for rb in self._return_bindings:
                            if rb.call_id == pending_call_id and rb.assigned_to is None:
                                rb.assigned_to = var_name
                                rb.caller_step = target_step.step_index if target_step else self._step_index
                                break
                        matched_call_ids.append(pending_call_id)
                        break
            for cid in matched_call_ids:
                self._pending_return.pop(cid, None)

        # Compute container deltas for mutated vars
        container_deltas = []
        for name in mutated:
            old = prev_snapshots.get(name) if prev_snapshots else None
            new = current_snapshots.get(name)
            if not old or not new or not old.container_keys or not new.container_keys:
                continue
            old_keys = set(old.container_keys)
            new_keys = set(new.container_keys)
            delta: dict = {'var': name, 'type': new.value_type}
            if new.value_type == 'list':
                added = [k for k in new.container_keys if k not in old_keys]
                removed = [k for k in old.container_keys if k not in new_keys]
                if added: delta['added_indices'] = added
                if removed: delta['removed_indices'] = removed
                # Check for value updates at shared indices
                shared = old_keys & new_keys
                # We don't store values per-key, so we can only detect structural changes
            elif new.value_type == 'dict':
                added = [k for k in new.container_keys if k not in old_keys]
                removed = [k for k in old.container_keys if k not in new_keys]
                if added: delta['added_keys'] = added
                if removed: delta['removed_keys'] = removed
            elif new.value_type == 'set':
                added = [k for k in new.container_keys if k not in old_keys]
                removed = [k for k in old.container_keys if k not in new_keys]
                if added: delta['added_values'] = added
                if removed: delta['removed_values'] = removed
            if len(delta) > 2:  # more than just var + type
                container_deltas.append(delta)

        # Attach the diff to the step whose line produced it
        if target_step is not None:
            target_step.changed_vars = changed
            target_step.new_vars = new_vars
            target_step.removed_vars = removed_vars
            target_step.mutated_vars = mutated
            target_step.rebound_vars = rebound
            target_step.container_deltas = container_deltas
            target_step.attr_changes = attr_changes
            # The post-execution locals of the line that just finished. The
            # pre-state stored on the step is the state BEFORE the line ran,
            # so anyone describing what the line did (narration, state diff)
            # must read this instead.
            target_step.after_variables = current_snapshots
            # Bump SSA versions for runtime mutations that AST Store context
            # cannot see (e.g., lst.append(x) — the line has no assignment).
            # Skip vars already version-bumped by that step's own AST writes.
            for v in mutated:
                key = (current_call_id, v)
                last = self._last_write_by_var.get(key)
                if last and last["step"] >= target_step.step_index:
                    continue
                prev_ver = last.get("version", 0) if last else 0
                self._last_write_by_var[key] = {"step": target_step.step_index, "version": prev_ver + 1}

        # Detect references between tracked vars
        alias_groups = self._detect_references(current_snapshots, frame)

        # ── AST read/write extraction + SSA versioning + RAW edges ──
        ast_rw = _extract_reads_writes(code_line)
        ast_reads = ast_rw["reads"]
        ast_writes_raw = ast_rw["writes"]

        # AST Store context is authoritative for which vars THIS line assigns —
        # it knows the target even though the line has not executed yet (line
        # events fire before execution). Runtime-only mutations (append/pop on
        # a line without assignment) are version-bumped where the diff is
        # attached to that line's step, above.
        actual_writes = list(ast_writes_raw)

        # IMPORTANT: Build RAW edges BEFORE bumping write versions.
        # For `a, b = b, a + b`, both `a` and `b` are reads AND writes.
        # The read uses the PREVIOUS version; the write creates the NEW version.
        # We must look up the previous write for reads before overwriting it.
        step_ssa: Dict[str, int] = {}

        # 1. Build RAW edges for reads (using previous write versions)
        for v in ast_reads:
            if v not in current_snapshots:
                continue
            key = (current_call_id, v)
            last = self._last_write_by_var.get(key)
            if last and last["step"] < self._step_index:
                read_ver = last["version"]
                self._data_dependencies.append(DataDependency(
                    source_step=last["step"],
                    target_step=self._step_index,
                    variable=v,
                    source_version=read_ver,
                    target_version=read_ver,  # read uses the version that was written
                    dependency_type="read-after-write",
                ))

        # 2. Bump SSA version for each write (per-variable versioning)
        for v in actual_writes:
            key = (current_call_id, v)
            prev_ver = self._last_write_by_var.get(key, {}).get("version", 0)
            new_ver = prev_ver + 1
            self._last_write_by_var[key] = {"step": self._step_index, "version": new_ver}
            step_ssa[v] = new_ver

        # 3. Carry forward versions for vars that exist but weren't written
        for name in current_snapshots:
            if name not in step_ssa:
                key = (current_call_id, name)
                step_ssa[name] = self._last_write_by_var.get(key, {}).get("version", 0)

        step = ExecutionStep(
            step_index=self._step_index,
            file_path=file_path,
            line_number=line_no,
            code_line=code_line,
            function_name=func_name,
            variables=current_snapshots,
            # The diff observed at this event belongs to the previous step of
            # this frame (already attached there). This step's own effect is
            # filled in by the next event in the same frame.
            changed_vars=[],
            new_vars=[],
            removed_vars=[],
            mutated_vars=[],
            rebound_vars=[],
            alias_groups=alias_groups,
            container_deltas=[],
            depth=self._depth,
            call_id=current_call_id,
            indent=indent,
            block_id=current_block_id,
            ast_reads=ast_reads,
            ast_writes=actual_writes,
            ssa_versions=step_ssa,
        )

        self._steps.append(step)
        self._frame_prev_locals[current_call_id] = current_snapshots
        self._frame_last_step[current_call_id] = step
        self._step_index += 1

    def _detect_references(
        self, snapshots: Dict[str, VariableSnapshot], frame
    ) -> List[List[str]]:
        """Detect which variables reference the same object. Returns alias groups."""
        id_to_names: Dict[int, List[str]] = {}
        for name, snap in snapshots.items():
            id_to_names.setdefault(snap.memory_id, []).append(name)

        alias_groups = []
        for mem_id, names in id_to_names.items():
            if len(names) > 1:
                alias_groups.append(sorted(names))
                for name in names:
                    others = [n for n in names if n != name]
                    if others:
                        snapshots[name].is_reference_to = others[0]
        return alias_groups


class _RecordingLimitReached(BaseException):
    """Raised inside the trace hook to abort a runaway recorded call.

    BaseException (not Exception) so `except Exception` in user code cannot
    swallow it; if a bare `except:` does, the hook raises again on the next
    line event.
    """

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class _WallClockTimeout(BaseException):
    """Injected into the running thread by the watchdog when time_limit expires.

    A one-line tight loop (`while True: pass`) produces no further line events
    on Python 3.10 after its first one, so the trace hook never runs again and
    its deadline check cannot fire. The watchdog thread injects this exception
    instead.
    """


def _inject_async_exception(thread_id: int, exc_type: type) -> None:
    """Schedule `exc_type` to be raised in `thread_id` (best effort)."""
    try:
        ctypes.pythonapi.PyThreadState_SetAsyncExc(
            ctypes.c_ulong(thread_id), ctypes.py_object(exc_type),
        )
    except Exception:
        pass


def _start_watchdog(thread_id: int, delay: float, fired: Callable[[], bool],
                    lock: threading.Lock):
    """Start a daemon timer that injects `_WallClockTimeout` after `delay`.

    `fired()` is checked under `lock` so the timer either injects before the
    caller's cleanup clears pending injections, or sees the call has already
    finished and does nothing. Without the lock, a slow timer thread could
    inject the timeout *after* the call returned (and after the cleanup
    cleared it), leaving a pending exception that fires in whatever code
    runs next on this thread.
    Returns the Timer so the caller can cancel it.
    """
    def _fire():
        with lock:
            if not fired():
                _inject_async_exception(thread_id, _WallClockTimeout)

    timer = threading.Timer(delay, _fire)
    timer.daemon = True
    timer.start()
    return timer


def record_function(
    func: Callable,
    *args,
    target_files: Optional[Set[str]] = None,
    max_steps: Optional[int] = None,
    time_limit: Optional[float] = None,
    capture_exceptions: bool = False,
    **kwargs,
) -> Tuple[Any, ExecutionTimeline]:
    """Run function, return (result, timeline).

    max_steps / time_limit bound the recording so a runaway submission
    cannot hang the caller: the call is aborted and the partial timeline is
    returned with `timeline.limit_reason` set ('steps' or 'time').

    capture_exceptions: when True, an exception raised by the function does
    not escape — the partial timeline is returned with `timeline.error` set
    so the failure can still be replayed and explained.
    """
    recorder = StateRecorder(
        target_files=target_files, max_steps=max_steps, time_limit=time_limit,
    )
    recorder.start()
    result = None
    exc = None
    limit_hit = False
    done = [False]
    thread_id = threading.get_ident()
    timer = None
    watchdog_lock = threading.Lock()
    if time_limit:
        timer = _start_watchdog(thread_id, time_limit, lambda: done[0], watchdog_lock)
    try:
        result = func(*args, **kwargs)
    except _RecordingLimitReached:
        limit_hit = True
    except _WallClockTimeout:
        limit_hit = True
        recorder._limit_reason = recorder._limit_reason or 'time'
    except Exception as e:
        exc = e
    finally:
        # Mark finished and clear any pending injection under the watchdog
        # lock: the timer either injected before this block (we clear it now)
        # or runs after it and sees done == True (no injection). If a timeout
        # injected just before we took the lock fires on this cleanup
        # bytecode, catch it and retry so the clear still happens.
        while True:
            try:
                with watchdog_lock:
                    done[0] = True
                    if timer is not None:
                        timer.cancel()
                    recorder.stop()
                    if time_limit:
                        try:
                            ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(thread_id), None)
                        except Exception:
                            pass
                break
            except _WallClockTimeout:
                continue
    timeline = recorder.get_timeline()
    if exc is not None:
        timeline.error = _describe_exception(exc, timeline, target_files)
        if not capture_exceptions:
            raise exc
        return None, timeline
    if limit_hit:
        return None, timeline
    return result, timeline


def _describe_exception(exc: BaseException, timeline: ExecutionTimeline,
                        target_files: Optional[Set[str]]) -> dict:
    """Locate an escaped exception in the partial timeline.

    Walks the traceback to the innermost frame belonging to the recorded
    code and matches it to the last timeline step on that line.
    """
    user_files: Set[str] = set()
    if target_files:
        user_files = {os.path.abspath(f) for f in target_files}
    else:
        user_files = {os.path.abspath(s.file_path) for s in timeline.steps}

    tb_frames = []
    tb = exc.__traceback__
    while tb is not None:
        tb_frames.append((os.path.abspath(tb.tb_frame.f_code.co_filename), tb.tb_lineno))
        tb = tb.tb_next

    line = None
    for filename, lineno in reversed(tb_frames):
        if filename in user_files:
            line = lineno
            break
    if line is None and tb_frames:
        line = tb_frames[-1][1]

    step_index = None
    if line is not None:
        for step in reversed(timeline.steps):
            if step.line_number == line:
                step_index = step.step_index
                break

    return {
        "type": type(exc).__name__,
        "message": str(exc),
        "line": line,
        "step": step_index,
    }
