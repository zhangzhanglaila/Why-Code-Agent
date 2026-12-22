"""Analysis service — orchestration layer between routes and engine.

Routes = transport (parse request, call service, return response)
Services = orchestration (business logic, calling multiple engines)
Dynamic = engine (pure computation)
"""

from __future__ import annotations
import ast
import inspect
import json
import os
import sys
import tempfile
import traceback
from typing import Any, Dict, Optional, Tuple

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, PROJECT_ROOT)

from dynamic.runtime.recorder import record_function, ExecutionTimeline
from dynamic.runtime.pdg import RuntimePDG
from dynamic.semantic.facts import FactExtractor
from dynamic.semantic.narrative import NarrativeEngine
from api.input_inference import infer_args
from api.services.helpers import normalize_code_entrypoint, import_code_as_module, cache_put, cache_get

# A recorded run past these bounds is not replayable (or is a runaway loop):
# abort it and return the partial timeline together with a plain explanation.
EXECUTION_STEP_LIMIT = 2000
EXECUTION_TIME_LIMIT = 2.0


class NeedsInputError(ValueError):
    """The function has required parameters we cannot guess.

    Carries the parameter names so the UI can ask the user to fill them in.
    """

    def __init__(self, params: list, message: str):
        super().__init__(message)
        self.params = params


def _resolve_entrypoint(module: Any, func_name: str) -> Tuple[Any, str]:
    """Resolve func_name to a callable: a top-level function or
    `ClassName.method` (a bound method on a freshly constructed instance).

    Returns (callable_or_None, resolved_name).
    """
    if "." in func_name:
        class_name, _, method_name = func_name.partition(".")
        cls = getattr(module, class_name, None)
        if isinstance(cls, type):
            instance = None
            try:
                instance = cls()
            except Exception:
                instance = None
            if instance is None:
                try:
                    init = cls.__init__
                    init_args, init_meta = infer_args(init, "", func_name=f"{class_name}.__init__")
                    if init_meta.get("unknown"):
                        raise TypeError("需要参数")
                    instance = cls(*init_args)
                except Exception:
                    raise ValueError(
                        f"自动创建不了 {class_name} 的实例（它的 __init__ 需要参数），"
                        f"所以没法分析它的方法 {method_name}。"
                    ) from None
            method = getattr(instance, method_name, None)
            if method is None or not callable(method):
                return None, func_name
            return method, func_name
    func = getattr(module, func_name, None)
    return func, func_name


def prepare_execution(
    code: str, func_name: str = "", language: str = "python",
    arg_overrides: Optional[Dict[str, Any]] = None,
    analysed_func_name: Optional[str] = None,
) -> Tuple[Any, Any, ExecutionTimeline, Any, Optional[str]]:
    """Common execution pipeline: extract func → import → infer args → record.

    Returns (module, func, timeline, result, func_file).
    Caller must clean up func_file.
    """
    if (language or "python") not in ("python", ""):
        raise ValueError(f"目前只能运行和分析 Python 代码，暂不支持 {language}。")
    code, func_name, wrapped_script = normalize_code_entrypoint(code, func_name)
    try:
        ast.parse(code)
    except SyntaxError as e:
        raise SyntaxError(f"第 {e.lineno} 行有语法错误：{e.msg}") from None
    if not func_name:
        raise ValueError("No executable entrypoint found. Define a function or provide runnable top-level code.")

    try:
        module = import_code_as_module(code)
    except SyntaxError as e:
        raise SyntaxError(f"第 {e.lineno} 行有语法错误：{e.msg}") from None
    except Exception as e:
        line = _user_frame_line(e, None)
        where = f"第 {line} 行" if line else "函数外面"
        raise ValueError(f"代码{where}运行出错：{type(e).__name__}: {e}") from None

    func, resolved_name = _resolve_entrypoint(module, func_name)
    if func is None:
        raise ValueError(
            f"Function '{func_name}' was not found as a top-level function in the submitted code."
        )
    if callable(func) and not (inspect.isfunction(func) or inspect.ismethod(func)):
        raise ValueError(
            f"'{func_name}' is not a user-defined top-level function. Select or define a top-level function to analyze."
        )
    target = getattr(func, "__func__", func)
    if getattr(target, "__module__", None) != module.__name__:
        raise ValueError(
            f"'{func_name}' is not a user-defined top-level function. Select or define a top-level function to analyze."
        )
    func_file = os.path.abspath(target.__code__.co_filename)

    inferred_args, arg_meta = infer_args(func, code, func_name=resolved_name)
    param_names = [
        p for p in inspect.signature(func).parameters
        if p not in ("self", "cls")
    ]
    args_list = list(inferred_args)
    unknown = list(arg_meta.get("unknown") or [])
    missing = [p for p in unknown if not (arg_overrides and p in arg_overrides)]
    if missing:
        raise NeedsInputError(
            missing,
            "不知道该给参数 "
            + "、".join(missing)
            + " 传什么值 —— 请在下面的输入框里填上它的值，再重新运行。",
        )
    sources = {}
    for i, name in enumerate(param_names):
        if arg_overrides and name in arg_overrides:
            args_list[i] = arg_overrides[name]
            sources[name] = "override"
        elif name in unknown:
            sources[name] = "override"
        elif name in (arg_meta.get("classifications") or {}) and arg_meta["classifications"][name] == "default":
            sources[name] = "default"
        else:
            sources[name] = "inferred"
    inferred_args = tuple(args_list)
    result, timeline = record_function(
        func, *inferred_args, target_files={func_file},
        max_steps=EXECUTION_STEP_LIMIT, time_limit=EXECUTION_TIME_LIMIT,
        capture_exceptions=True,
    )
    timeline.entry_name = resolved_name
    timeline.call_args = {name: _jsonable(val) for name, val in zip(param_names, args_list)}
    timeline.arg_kinds = dict(arg_meta.get("classifications") or {})
    timeline.arg_sources = sources
    if wrapped_script:
        for step in timeline.steps:
            if getattr(step, "line_number", 0) > 1:
                step.line_number -= 1
        # Error line numbers were captured before the wrapper shift.
        if timeline.error and timeline.error.get("line"):
            timeline.error["line"] = max(1, timeline.error["line"] - 1)

    return module, func, timeline, result, func_file


def _signature_of_entrypoint(code: str, func_name: str) -> list:
    """Parameter list of the entry function, for the 'needs input' form."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return []
    target = func_name
    class_name = ""
    if "." in target:
        class_name, _, target = target.rpartition(".")
    if not target:
        return []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.FunctionDef) and node.name == target):
            continue
        if class_name:
            owner = [p for p in ast.walk(tree) if isinstance(p, ast.ClassDef) and p.name == class_name]
            if not owner or node not in owner[0].body:
                continue
        names = [a.arg for a in node.args.args if a.arg not in ("self", "cls")]
        defaults = {a.arg for a in node.args.defaults[-len(names):]} if node.args.defaults else set()
        return [
            {"name": n, "value": None, "has_default": n in defaults, "kind": "unknown", "source": "needed"}
            for n in names
        ]
    return []


def _user_frame_line(exc: BaseException, func_file: Optional[str]) -> Optional[int]:
    """Line number of the innermost traceback frame that belongs to the
    submitted snippet (or to the temp file we wrote for it)."""
    tb = exc.__traceback__
    line = None
    while tb is not None:
        filename = os.path.abspath(tb.tb_frame.f_code.co_filename)
        if filename == func_file or os.path.dirname(filename) == tempfile.gettempdir():
            line = tb.tb_lineno
        tb = tb.tb_next
    return line


def _jsonable(val: Any) -> Any:
    """Keep simple values as-is for JSON responses; render the rest."""
    if isinstance(val, (str, int, float, bool, type(None), list, dict)):
        try:
            json.dumps(val)
            return val
        except (TypeError, ValueError):
            pass
    return repr(val)


def _display_file(file_path: str) -> str:
    """User-facing file name — analyzed snippets live in anonymous temp files
    whose random names (tmpAbCdEf.py) mean nothing on screen."""
    if file_path and os.path.dirname(os.path.abspath(file_path)) == tempfile.gettempdir():
        return "snippet.py"
    return os.path.basename(file_path or "")


def build_steps_data(timeline: ExecutionTimeline) -> list:
    """Convert ExecutionTimeline to serializable step dicts."""
    steps_data = []
    for step in timeline.steps:
        var_states = {}
        for name, snap in step.variables.items():
            var_states[name] = {
                "value": snap.value_repr,
                "type": snap.value_type,
                "changed": name in step.changed_vars,
                "is_new": name in step.new_vars,
                "memory_id": snap.memory_id,
                "is_alias_of": snap.is_reference_to,
                "attrs": snap.attrs,
                "attr_refs": snap.attr_refs,
            }
        steps_data.append({
            "index": step.step_index,
            "file": _display_file(step.file_path),
            "line": step.line_number,
            "code": step.code_line,
            "func": step.function_name,
            "vars": var_states,
            "changed": step.changed_vars,
            "new_vars": step.new_vars,
            "removed": step.removed_vars,
            "mutated": step.mutated_vars,
            "rebound": step.rebound_vars,
            "alias_groups": step.alias_groups,
            "container_deltas": step.container_deltas,
            "depth": step.depth,
            "indent": step.indent,
            "block_id": step.block_id,
            "call_id": step.call_id,
            "ast_reads": step.ast_reads,
            "ast_writes": step.ast_writes,
            "ssa_versions": step.ssa_versions,
            "return_value": step.return_value,
            "attr_changes": step.attr_changes,
            "raised_error": step.raised_error,
            "line_runs": step.line_runs,
            "before_vars": {
                name: {"value": snap.value_repr, "type": snap.value_type}
                for name, snap in (step.before_variables or {}).items()
            },
        })
    return steps_data


def build_semantic_context(timeline: ExecutionTimeline) -> dict:
    """Build SemanticExecutionModel + facts + narrative engine from timeline."""
    from dynamic.semantic_ir import build_from_pdg

    pdg = RuntimePDG.from_timeline(timeline)
    model = build_from_pdg(pdg)  # lower to semantic IR
    facts = FactExtractor(model).extract_all()
    narrative_engine = NarrativeEngine(model, facts)

    # Build causal chain via backward slice on last step
    causal_chain = []
    root_causes = []
    if timeline.steps:
        last = timeline.steps[-1]
        target_var = last.ast_reads[0] if last.ast_reads else (last.ast_writes[0] if last.ast_writes else '')
        try:
            sr = pdg.backward_slice(last.step_index, target_var)
            causal_chain = [
                {'source': e.source, 'target': e.target, 'var': e.var, 'kind': e.kind}
                for e in sr.edges
            ]
            root_causes = sr.root_causes
        except Exception:
            pass

    return {
        "pdg": pdg,       # kept for backward_slice/forward_impact (runtime ops)
        "model": model,   # semantic IR — all semantic modules use this
        "facts": facts,
        "narrative_engine": narrative_engine,
        "causal_chain": causal_chain,
        "root_causes": root_causes,
    }


def _describe_timeline_status(timeline: ExecutionTimeline) -> dict:
    """Extra response fields describing abnormal endings (exception / limit)."""
    out: dict = {}
    if timeline.error:
        err = timeline.error
        out["execution_error"] = dict(err)
    if timeline.limit_reason:
        if timeline.limit_reason == 'time':
            msg = (f"跑得太久了（超过 {EXECUTION_TIME_LIMIT:g} 秒），已经停下来，"
                   f"只保留前面跑到的 {len(timeline.steps)} 步。")
        else:
            msg = (f"步数太多（超过 {EXECUTION_STEP_LIMIT} 步），像是停不下来的循环，"
                   f"已经停下来，只保留前面跑到的 {len(timeline.steps)} 步。")
        out["limit"] = {"reason": timeline.limit_reason, "message": msg}
    return out


def _zero_step_failure(timeline: ExecutionTimeline) -> Optional[dict]:
    """Failed before a single line ran (e.g. a top-level NameError):
    there is nothing to replay, so report the failure itself."""
    if not (timeline.error and not timeline.steps):
        return None
    err = timeline.error
    where = f"第 {err['line']} 行" if err.get('line') else ""
    msg = f"{where}出错了：{err['type']}: {err['message']}"
    return {"success": False, "error": msg, "error_type": err['type'],
            "execution_error": dict(err), "traceback": traceback.format_exc()}


def _build_insight_from_timeline(
    code: str, func: Any, requested_func_name: str,
    timeline: ExecutionTimeline, result: Any,
    arg_overrides: Optional[Dict[str, Any]] = None,
) -> dict:
    """Assemble the insight response from an already-recorded timeline."""
    from reasoning.insight_summarizer import summarize_insight
    from reasoning.result_explainer import explain_result

    actual_func_name = getattr(func, "__name__", None) or requested_func_name
    sig = inspect.signature(func)
    steps_data = build_steps_data(timeline)
    insight = summarize_insight(timeline, result, actual_func_name)
    explanation = explain_result(timeline, result, actual_func_name)

    # Semantic narration
    _apply_narration(code, steps_data)
    # The patterns insight detected, with the step spans where they happened —
    # the UI highlights them while replaying.
    detected_patterns = [p.to_detected() for p in insight.patterns]

    # Semantic context
    ctx = build_semantic_context(timeline)

    session_id = str(id(timeline))
    cache_put(session_id, {
        "timeline": timeline,
        "steps_data": steps_data,
        "result": result,
        "pdg": ctx["pdg"],
        "facts": ctx["facts"],
        "narrative_engine": ctx["narrative_engine"],
    })

    status = _describe_timeline_status(timeline)
    # An aborted run has no return value — don't claim it returned None.
    if timeline.error or timeline.limit_reason:
        result_field = None
    else:
        result_field = {"value": repr(result), "type": type(result).__name__}

    # The full steps_data (with SSA versions, memory ids, alias groups…) stays
    # in the server-side cache for follow-up queries; the browser only gets
    # what the two tabs actually render. A 2000-step runaway loop would
    # otherwise ship ~3.7 MB of JSON (and it was sent twice: `timeline`
    # and `steps` were the same list).
    response = {
        "success": True,
        "session_id": session_id,
        "func_name": actual_func_name,
        "inputs": [
            {
                "name": p,
                "value": timeline.call_args.get(
                    p,
                    sig.parameters[p].default if sig.parameters[p].default is not inspect.Parameter.empty else None,
                ),
                "has_default": sig.parameters[p].default is not inspect.Parameter.empty,
                "kind": timeline.arg_kinds.get(p, ""),
                "source": timeline.arg_sources.get(p, ""),
            }
            for p in sig.parameters if p not in ("self", "cls")
        ],
        "insight": insight,
        "explanation": explanation,
        "result": result_field,
        "timeline": _slim_steps_for_response(steps_data),
        "total_steps": len(steps_data),
        "causal_chain": ctx["causal_chain"],
        "root_causes": ctx["root_causes"],
        "narrative_engine": str(ctx["narrative_engine"]),
        "pdg_stats": {
            "nodes": ctx["pdg"].node_count,
            "edges": ctx["pdg"].edge_count,
            "data_edges": ctx["pdg"].data_edge_count,
            "control_edges": ctx["pdg"].control_edge_count,
        },
        "facts_count": len(ctx["facts"]),
        "detected_patterns": detected_patterns,
    }
    response.update(status)
    return response


# Fields the browser renders or uses to replay. Everything else in a step
# (SSA versions, memory ids, alias groups, container deltas, raw AST
# read/write lists, indentation, block ids) is server-side bookkeeping.
_RESPONSE_STEP_KEYS = (
    "index", "file", "line", "code", "func", "changed", "new_vars", "removed",
    "depth", "call_id", "ast_reads", "block_id",
    "event_type", "narration", "semantic_tags", "visual_priority", "pointer_move",
    "attr_changes",
)


def _slim_steps_for_response(steps_data: list) -> list:
    """Drop bookkeeping fields the UI never reads from each step payload."""
    slim: list = []
    for sd in steps_data:
        item = {k: sd[k] for k in _RESPONSE_STEP_KEYS if k in sd}
        item["vars"] = {
            name: {
                "value": snap.get("value"),
                "type": snap.get("type"),
                "changed": snap.get("changed", False),
                "is_new": snap.get("is_new", False),
            }
            for name, snap in (sd.get("vars") or {}).items()
        }
        slim.append(item)
    return slim


def build_insight_response(
    code: str, func_name: str = "", language: str = "python",
    arg_overrides: Optional[Dict[str, Any]] = None,
) -> dict:
    """Full insight pipeline: execute → analyze → build response."""
    func_file = None
    try:
        module, func, timeline, result, func_file = prepare_execution(
            code, func_name, language, arg_overrides=arg_overrides,
        )
    except NeedsInputError as e:
        sig = _signature_of_entrypoint(code, func_name)
        return {
            "success": False,
            "error": str(e),
            "error_type": "NeedsInputError",
            "needed_inputs": [
                {
                    "name": name,
                    "value": None,
                    "has_default": False,
                    "kind": "unknown",
                    "source": "needed",
                }
                for name in e.params
            ],
            "inputs": sig,
            "traceback": traceback.format_exc(),
        }
    except Exception as e:
        return {"success": False, "error": str(e), "error_type": type(e).__name__, "traceback": traceback.format_exc()}

    failure = _zero_step_failure(timeline)
    if failure:
        return failure

    try:
        return _build_insight_from_timeline(
            code, func, func_name, timeline, result, arg_overrides,
        )
    except Exception as e:
        return {"success": False, "error": str(e), "traceback": traceback.format_exc()}
    finally:
        if func_file:
            try:
                os.unlink(func_file)
            except OSError:
                pass


def _build_structure_steps(steps_data: list) -> list:
    """Per-step object graph for user-defined objects (linked list, tree…).

    Built from the same timeline as the replay — no second execution. Each
    variable snapshot carries the object's attributes (`attrs`) and which
    attributes point at another object (`attr_refs`), so we can draw nodes
    and pointers. Only steps that actually hold such objects are emitted; a
    run over plain numbers/lists gets an empty list.
    """
    from dynamic.semantic.causal_chain import CausalChainEngine

    entries = []
    prev_nodes: Dict[str, dict] = {}
    prev_bindings: Dict[str, int] = {}
    max_nodes = 24
    for sd in steps_data:
        nodes: Dict[str, dict] = {}
        bindings: Dict[str, int] = {}
        for name, snap in (sd.get("vars") or {}).items():
            attrs = snap.get("attrs")
            mid = snap.get("memory_id")
            if not attrs or mid is None:
                continue
            bindings[name] = mid
            key = str(mid)
            if key in nodes or len(nodes) >= max_nodes:
                continue
            refs = snap.get("attr_refs") or {}
            nodes[key] = {
                "id": mid,
                "type": snap.get("type") or "",
                "val": attrs.get("val", ""),
                "attrs": attrs,
                "refs": {k: v for k, v in refs.items() if v is not None},
                "label": CausalChainEngine._readable_value(snap),
            }
        if not nodes:
            prev_nodes = {}
            prev_bindings = {}
            continue
        changed_nodes = []
        changed_edges = []
        for key, node in nodes.items():
            old = prev_nodes.get(key)
            if old is None:
                changed_nodes.append(node["id"])
            elif old.get("attrs") != node["attrs"] or old.get("refs") != node["refs"]:
                changed_nodes.append(node["id"])
                for attr, target in node["refs"].items():
                    if old.get("refs", {}).get(attr) != target:
                        changed_edges.append([node["id"], attr, target])
        # Re-pointing a variable also counts as a change to the object graph.
        for name, mid in bindings.items():
            if name in prev_bindings and prev_bindings[name] != mid:
                if mid not in changed_nodes:
                    changed_nodes.append(mid)
        entries.append({
            "step": sd.get("index", len(entries)),
            "nodes": list(nodes.values()),
            "bindings": bindings,
            "changed_nodes": changed_nodes,
            "changed_edges": changed_edges,
        })
        prev_nodes, prev_bindings = nodes, bindings
    return entries


def _build_replay_payload(timeline: ExecutionTimeline, steps_data: list) -> dict:
    """Causal chain + failure attribution + call graph for the replay tab.

    Built from an already-executed timeline — the bundle endpoint must not
    run the user's code a second time for the replay panels.
    """
    from dynamic.semantic.causal_chain import CausalChainEngine
    from dynamic.semantic.failure_attribution import FailureAttribution

    analysis = CausalChainEngine.analyze(
        steps_data, block_meta=timeline.block_meta,
        error=timeline.error, limit_reason=timeline.limit_reason,
    )
    attribution = FailureAttribution.analyze(
        steps_data, error=timeline.error, limit_reason=timeline.limit_reason,
    )
    call_graph = [
        {
            "call_id": evt.call_id,
            "parent_call_id": evt.parent_call_id,
            "function": evt.function_name,
            "args": {k: v["value"] for k, v in evt.args.items()},
            "return_value": evt.return_value["value"] if evt.return_value else None,
            "return_step": evt.return_step,
            "depth": evt.depth,
            "start_line": evt.start_line,
            "end_line": evt.end_line,
        }
        for evt in timeline.call_events
    ]
    return {
        "causal_chain": analysis,
        "attribution": attribution,
        "call_graph": call_graph,
        "structure": _build_structure_steps(steps_data),
    }


def build_analysis_bundle(
    code: str, func_name: str = "", language: str = "python",
    arg_overrides: Optional[Dict[str, Any]] = None,
) -> dict:
    """One execution feeding both tabs: insight + replay payload."""
    response = build_insight_response(code, func_name, language, arg_overrides)
    if not response.get("success"):
        return response
    # The insight response was assembled from its own execution; rebuild the
    # replay half from the same timeline so both tabs describe one run.
    try:
        session = cache_get(response.get("session_id", ""))
        timeline = session.get("timeline") if session else None
        full_steps = session.get("steps_data") if session else None
    except Exception:
        timeline = None
        full_steps = None
    if timeline is None:
        return response
    # Use the full server-side steps (with attrs / memory ids) so the causal
    # chain can render `<Node object>` as `Node(3)` — the response's slimmed
    # timeline has already dropped those fields.
    steps_data = full_steps or build_steps_data(timeline)
    response["replay"] = _build_replay_payload(timeline, steps_data)
    return response


def _apply_narration(code: str, steps_data: list) -> None:
    """Attach plain-language narration to each step in place."""
    try:
        from dynamic.semantic.narrator import SemanticNarrator
        narrator = SemanticNarrator(code)
        prev_depth = 0
        for sd in steps_data:
            event = narrator.analyze_step(
                sd.get("code", ""),
                sd.get("vars", {}),
                depth=sd.get("depth", 0),
                prev_depth=prev_depth,
                step_index=sd.get("index", 0),
                call_id=sd.get("call_id", 0),
                return_value=sd.get("return_value"),
                attr_changes=sd.get("attr_changes"),
                raised_error=sd.get("raised_error"),
                line_runs=sd.get("line_runs"),
                before_vars=sd.get("before_vars"),
                current_func=sd.get("func"),
            )
            sd["event_type"] = event.event_type
            sd["narration"] = event.narration
            sd["semantic_tags"] = event.semantic_tags
            sd["visual_priority"] = event.visual_priority
            if event.pointer_move:
                sd["pointer_move"] = {
                    "pointer": event.pointer_move.pointer,
                    "from_object": event.pointer_move.from_object,
                    "to_object": event.pointer_move.to_object,
                }
            prev_depth = sd.get("depth", 0)
    except Exception:
        pass
