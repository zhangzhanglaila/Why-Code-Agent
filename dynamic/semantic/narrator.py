"""
AST-based Semantic Narrator — Rule-based plugin architecture.

Each semantic rule handles one AST node type.
The RuleRegistry dispatches to the first matching rule.

Architecture:
    RuleRegistry
    ├── AssignRule
    ├── AugAssignRule
    ├── ConditionRule
    ├── ReturnRule
    ├── LoopRule
    ├── RecursiveCallRule
    ├── PointerMoveRule
    ├── ListOpRule
    ├── ClassDefRule
    └── FallbackRule
"""

from __future__ import annotations
import ast
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple


# Marker returned when an expression cannot be evaluated from repr snapshots.
_UNKNOWN = object()

_CMP_STR = {
    ast.Eq: '==', ast.NotEq: '!=', ast.Lt: '<', ast.LtE: '<=',
    ast.Gt: '>', ast.GtE: '>=', ast.Is: 'is', ast.IsNot: 'is not',
    ast.In: 'in', ast.NotIn: 'not in',
}


def _op_str(op: Any) -> str:
    op_map = {
        ast.Add: '+', ast.Sub: '-', ast.Mult: '*', ast.Div: '/',
        ast.Mod: '%', ast.Pow: '**', ast.FloorDiv: '//',
        ast.USub: '-', ast.UAdd: '+', ast.Not: 'not',
        ast.And: 'and', ast.Or: 'or',
    }
    return op_map.get(op, '?')


def _attr_path(node: ast.AST) -> str:
    """Dotted path of an attribute target: `self.items.count` → 'self.items.count'."""
    if isinstance(node, ast.Attribute):
        base = _attr_path(node.value)
        return f'{base}.{node.attr}' if base else node.attr
    if isinstance(node, ast.Name):
        return node.id
    return ''


def _object_label(snap: Dict[str, Any]) -> str:
    """`<Node object>` → `Node(3)` using the snapshot's public attributes.

    A bare `<Node object>` tells a learner nothing; the node's own value is
    the one thing they care about when a pointer moves.
    """
    attrs = snap.get('attrs') or {}
    tname = snap.get('type') or 'object'
    if not isinstance(attrs, dict) or not attrs:
        return ''
    if 'val' in attrs:
        return f'{tname}({attrs["val"]})'
    parts = ', '.join(f'{k}={v}' for k, v in list(attrs.items())[:3])
    return f'{tname}({parts})' if parts else ''


def _attr_value_show(vars_snapshot: Dict[str, Any], ch: dict) -> str:
    """Readable new value for an attribute change: `<Node object>` on
    `n1.next = n2` becomes `Node(7)` when the target object is known."""
    new = ch.get("new")
    if not (isinstance(new, str) and new.startswith('<') and new.endswith(' object>')):
        return str(new)
    holder = vars_snapshot.get(ch.get("var"))
    if not isinstance(holder, dict):
        return str(new)
    target_id = (holder.get("attr_refs") or {}).get(ch.get("attr"))
    if target_id is None:
        return str(new)
    for snap in vars_snapshot.values():
        if isinstance(snap, dict) and snap.get("memory_id") == target_id:
            label = _object_label(snap)
            if label:
                return label
    return str(new)


# ─── IR Types ───────────────────────────────────────────────────

@dataclass
class PointerMove:
    pointer: str
    from_object: Optional[str] = None
    to_object: Optional[str] = None
    via: str = ''  # 'next', 'left', 'right', etc.

@dataclass
class HeapMutation:
    object_id: str
    field: str
    old_value: Optional[str] = None
    new_value: Optional[str] = None

@dataclass
class ExecutionEvent:
    """Unified execution event IR — the core data model."""
    step: int = 0
    event_type: str = 'unknown'
    narration: str = ''
    semantic_tags: List[str] = field(default_factory=list)
    depth: int = 0
    call_id: int = 0
    depth_delta: int = 0
    pointer_move: Optional[PointerMove] = None
    heap_mutations: List[HeapMutation] = field(default_factory=list)
    target_var: Optional[str] = None
    visual_priority: int = 0  # Higher = more important for visualization


# ─── Rule Base ──────────────────────────────────────────────────

class SemanticRule(ABC):
    """Base class for semantic analysis rules."""

    @abstractmethod
    def match(self, stmt: ast.AST, code: str, vars_: Dict[str, Any], depth: int) -> bool:
        """Return True if this rule handles this statement."""
        ...

    @abstractmethod
    def narrate(self, stmt: ast.AST, code: str, vars_: Dict[str, Any],
                depth: int, depth_delta: int, func_names: set, class_names: set) -> ExecutionEvent:
        """Generate semantic event for this statement."""
        ...

    def _get_name(self, node: ast.AST) -> str:
        if isinstance(node, ast.Name):
            return node.id
        if isinstance(node, ast.Attribute):
            return f'{self._get_name(node.value)}.{node.attr}'
        if isinstance(node, ast.Subscript):
            return f'{self._get_name(node.value)}[{self._expr_to_str(node.slice)}]'
        if isinstance(node, (ast.Tuple, ast.List)):
            return ', '.join(self._get_name(e) for e in node.elts)
        return '?'

    def _expr_to_str(self, node: ast.AST) -> str:
        if isinstance(node, ast.Name):
            return node.id
        if isinstance(node, ast.Constant):
            return repr(node.value)
        if isinstance(node, ast.Attribute):
            return f'{self._expr_to_str(node.value)}.{node.attr}'
        if isinstance(node, ast.Call):
            name = self._call_name(node)
            args = ', '.join(self._expr_to_str(a) for a in node.args)
            kwargs = ', '.join(f'{kw.arg}={self._expr_to_str(kw.value)}' for kw in node.keywords if kw.arg)
            parts = ', '.join(p for p in (args, kwargs) if p)
            return f'{name}({parts})'
        if isinstance(node, ast.BinOp):
            return f'{self._expr_to_str(node.left)} {_op_str(type(node.op))} {self._expr_to_str(node.right)}'
        if isinstance(node, ast.Compare):
            parts = [self._expr_to_str(node.left)]
            for op, comparator in zip(node.ops, node.comparators):
                parts.append(_CMP_STR.get(type(op), '?'))
                parts.append(self._expr_to_str(comparator))
            return ' '.join(parts)
        if isinstance(node, ast.Subscript):
            return f'{self._expr_to_str(node.value)}[{self._expr_to_str(node.slice)}]'
        if isinstance(node, ast.Slice):
            lower = self._expr_to_str(node.lower) if node.lower else ''
            upper = self._expr_to_str(node.upper) if node.upper else ''
            step = f':{self._expr_to_str(node.step)}' if node.step else ''
            return f'{lower}:{upper}{step}'
        if isinstance(node, ast.List):
            return '[' + ', '.join(self._expr_to_str(e) for e in node.elts) + ']'
        if isinstance(node, ast.Dict):
            pairs = []
            for k, v in zip(node.keys, node.values):
                if k is None:
                    pairs.append(f'**{self._expr_to_str(v)}')
                else:
                    pairs.append(f'{self._expr_to_str(k)}: {self._expr_to_str(v)}')
            return '{' + ', '.join(pairs) + '}'
        if isinstance(node, ast.Tuple):
            elts = ', '.join(self._expr_to_str(e) for e in node.elts)
            return f'({elts})'
        if isinstance(node, ast.ListComp) or isinstance(node, ast.DictComp) \
                or isinstance(node, ast.SetComp) or isinstance(node, ast.GeneratorExp):
            return self._comp_to_str(node)
        if isinstance(node, ast.UnaryOp):
            return f'{_op_str(type(node.op))}{self._expr_to_str(node.operand)}'
        if isinstance(node, ast.BoolOp):
            op = 'and' if isinstance(node.op, ast.And) else 'or'
            return f' {op} '.join(self._expr_to_str(v) for v in node.values)
        if isinstance(node, ast.JoinedStr):
            return 'f"…"'
        return '…'

    def _call_name(self, node: ast.Call) -> str:
        if isinstance(node.func, ast.Name):
            return node.func.id
        if isinstance(node.func, ast.Attribute):
            # Keep the receiver (`self.items.append`, `counts.get`, `math.sqrt`):
            # a bare `get(...)` or `append(...)` reads like a call to a
            # top-level function that does not exist.
            return f'{self._expr_to_str(node.func.value)}.{node.func.attr}'
        return '?'

    def _comp_to_str(self, node: ast.AST) -> str:
        """Readable comprehension/generator source, including `if` filters."""
        if isinstance(node, ast.DictComp):
            body = f'{self._expr_to_str(node.key)}: {self._expr_to_str(node.value)}'
            open_, close_ = '{', '}'
        elif isinstance(node, ast.ListComp):
            body = self._expr_to_str(node.elt)
            open_, close_ = '[', ']'
        elif isinstance(node, ast.SetComp):
            body = self._expr_to_str(node.elt)
            open_, close_ = '{', '}'
        else:  # GeneratorExp
            body = self._expr_to_str(node.elt)
            open_, close_ = '(', ')'
        parts: List[str] = []
        for g in node.generators:
            parts.append(f'for {self._get_name(g.target)} in {self._expr_to_str(g.iter)}')
            for cond in g.ifs:
                parts.append(f'if {self._expr_to_str(cond)}')
        return f'{open_}{body} {" ".join(parts)}{close_}'

    def _find_primary_var(self, node: ast.AST) -> Optional[str]:
        if isinstance(node, ast.Name):
            return node.id
        if isinstance(node, ast.Attribute):
            return self._find_primary_var(node.value)
        if isinstance(node, ast.UnaryOp):
            return self._find_primary_var(node.operand)
        if isinstance(node, ast.Compare):
            return self._find_primary_var(node.left)
        if isinstance(node, ast.BoolOp):
            for v in node.values:
                found = self._find_primary_var(v)
                if found:
                    return found
        if isinstance(node, ast.Subscript):
            return self._find_primary_var(node.value)
        return None

    def _is_none(self, node: ast.AST) -> bool:
        return isinstance(node, ast.Constant) and node.value is None

    def _var_val(self, vars_: Dict[str, Any], name: str) -> str:
        if not name or name == '?':
            return '?'
        v = vars_.get(name)
        if v is None:
            return '?'
        if isinstance(v, dict):
            raw = v.get('value', '?')
            if isinstance(raw, str) and raw.startswith('<') and raw.endswith(' object>'):
                shown = _object_label(v)
                if shown:
                    return shown[:40]
            return str(raw)[:40]
        return str(v)[:40]

    def _namespace(self, vars_: Dict[str, Any]) -> Dict[str, Any]:
        """Literal values of the variables we can safely evaluate against."""
        ns: Dict[str, Any] = {}
        for name, v in vars_.items():
            raw = v.get('value') if isinstance(v, dict) else v
            if raw is None:
                continue
            try:
                ns[name] = ast.literal_eval(str(raw))
            except Exception:
                continue
        return ns

    def _eval(self, node: ast.AST, vars_: Dict[str, Any]) -> Any:
        """Best-effort evaluation of an expression against the snapshot.

        Returns _UNKNOWN when the expression touches anything we cannot
        reconstruct from repr strings (function calls, objects, …)."""
        try:
            ns = self._namespace(vars_)
            expr = ast.Expression(body=node)
            ast.fix_missing_locations(expr)
            return eval(compile(expr, '<narrate>', 'eval'), {'__builtins__': {}}, ns)
        except Exception:
            return _UNKNOWN

    def _rhs_show(self, node: ast.AST, vars_: Dict[str, Any]) -> str:
        """Readable value of an expression: the variable's value when it is a
        plain variable, otherwise the source expression itself."""
        if isinstance(node, ast.Name):
            val = self._var_val(vars_, node.id)
            if val != '?':
                return val
        return self._expr_to_str(node)


# ─── Concrete Rules ─────────────────────────────────────────────

class AssignRule(SemanticRule):
    """Handles: x = expr, a, b = b, a + b, d[k] = v, obj.attr = v"""

    def match(self, stmt, code, vars_, depth):
        return isinstance(stmt, ast.Assign)

    def narrate(self, stmt, code, vars_, depth, depth_delta, func_names, class_names):
        targets = stmt.targets
        value = stmt.value

        # Tuple assignment: a, b = expr
        if len(targets) == 1 and isinstance(targets[0], (ast.Tuple, ast.List)):
            names = [self._get_name(t) for t in targets[0].elts]
            vals = [self._var_val(vars_, n) for n in names]
            if any(v == '?' for v in vals):
                # Subscript/attribute targets (`a[j], a[j+1] = ...`) have no
                # snapshot entry of their own. Say what the target expression
                # is instead of printing `a[j]=?`.
                rhs = ', '.join(self._expr_to_str(e) for e in (value.elts if isinstance(value, (ast.Tuple, ast.List)) else [value]))
                return ExecutionEvent(
                    event_type='assignment', narration=f'同时赋值：{", ".join(names)} = {rhs}',
                    semantic_tags=['tuple_unpack'], target_var=self._find_primary_var(targets[0].elts[0]),
                    depth_delta=depth_delta,
                )
            pairs = ', '.join(f'{n}={v}' for n, v in zip(names, vals))
            return ExecutionEvent(
                event_type='assignment', narration=f'同时赋值：{pairs}',
                semantic_tags=['tuple_unpack'], target_var=names[0],
                depth_delta=depth_delta,
            )

        target = targets[0]
        target_name = self._get_name(target)

        # x = Constructor() → node creation
        if isinstance(value, ast.Call):
            call_name = self._call_name(value)
            if call_name in class_names or call_name in ('Node', 'TreeNode', 'ListNode'):
                val = self._var_val(vars_, target_name)
                return ExecutionEvent(
                    event_type='assignment', narration=f'新建节点 {target_name}（值 {val}）',
                    semantic_tags=['node_creation', 'heap_alloc'],
                    target_var=target_name, depth_delta=depth_delta, visual_priority=2,
                )
            if call_name in func_names:
                args_str = ', '.join(self._expr_to_str(a) for a in value.args)
                val = self._var_val(vars_, target_name)
                shown = f' → {val}' if val != '?' else ''
                return ExecutionEvent(
                    event_type='recursive_call', narration=f'调用 {call_name}({args_str}){shown}',
                    semantic_tags=['recursion', 'function_call'],
                    target_var=target_name, depth_delta=depth_delta, visual_priority=5,
                )
            val = self._var_val(vars_, target_name)
            return ExecutionEvent(
                event_type='assignment',
                narration=f'{target_name} = {self._expr_to_str(value)} → {val}',
                semantic_tags=['function_call'], target_var=target_name, depth_delta=depth_delta,
            )

        val = self._var_val(vars_, target_name)

        # Subscript target: memo[i] = a
        if isinstance(target, ast.Subscript):
            rhs = self._rhs_show(value, vars_)
            shown = f'（{val}）' if val != '?' else ''
            return ExecutionEvent(
                event_type='assignment', narration=f'把 {rhs} 放进 {target_name}{shown}',
                semantic_tags=['mutation'], target_var=self._find_primary_var(target) or target_name,
                depth_delta=depth_delta,
            )

        # Attribute target: self.val = val, n1.next = n2
        if isinstance(target, ast.Attribute):
            obj = self._get_name(target.value)
            shown = f' → {val}' if val != '?' else ''
            return ExecutionEvent(
                event_type='assignment', narration=f'{obj}.{target.attr} = {self._rhs_show(value, vars_)}{shown}',
                semantic_tags=['mutation', 'pointer'], target_var=obj,
                depth_delta=depth_delta,
            )

        tags = ['initialization'] if val in ('0', '1', 'None', 'True', 'False', '{}', '[]', "''", '""') else []
        if val == '?':
            # The line did not produce a bound value for the target — e.g. the
            # expression raised before assigning. Show the source expression.
            return ExecutionEvent(
                event_type='assignment', narration=f'{target_name} = {self._expr_to_str(value)}',
                semantic_tags=tags, target_var=target_name, depth_delta=depth_delta,
            )
        return ExecutionEvent(
            event_type='assignment', narration=f'{target_name} = {val}',
            semantic_tags=tags, target_var=target_name, depth_delta=depth_delta,
        )


class AugAssignRule(SemanticRule):
    """Handles: x += expr, x.next = y"""

    def match(self, stmt, code, vars_, depth):
        return isinstance(stmt, ast.AugAssign)

    def narrate(self, stmt, code, vars_, depth, depth_delta, func_names, class_names):
        target_name = self._get_name(stmt.target)
        op = _op_str(type(stmt.op))
        val = self._var_val(vars_, target_name)

        if isinstance(stmt.target, ast.Attribute):
            obj = self._get_name(stmt.target.value)
            attr = stmt.target.attr
            return ExecutionEvent(
                event_type='pointer_update',
                narration=f'{obj}.{attr} {op}= {self._expr_to_str(stmt.value)}',
                semantic_tags=['pointer', 'mutation'], target_var=f'{obj}.{attr}',
                depth_delta=depth_delta,
            )

        if val == '?':
            return ExecutionEvent(
                event_type='assignment', narration=f'{target_name} {op}= {self._expr_to_str(stmt.value)}',
                semantic_tags=['accumulation'], target_var=target_name, depth_delta=depth_delta,
            )
        return ExecutionEvent(
            event_type='assignment', narration=f'{target_name} {op}= {self._expr_to_str(stmt.value)} → {val}',
            semantic_tags=['accumulation'], target_var=target_name, depth_delta=depth_delta,
        )


class ConditionRule(SemanticRule):
    """Handles: if x:, if not x:, if x is None:, while x:"""

    def match(self, stmt, code, vars_, depth):
        return isinstance(stmt, (ast.If, ast.While))

    def _verdict(self, test: ast.AST, vars_: Dict[str, Any]) -> str:
        """'真' / '假' when the condition can be evaluated from the snapshot,
        '' when it depends on something we cannot reconstruct."""
        result = self._eval(test, vars_)
        if result is _UNKNOWN:
            return ''
        return '真' if result else '假'

    def narrate(self, stmt, code, vars_, depth, depth_delta, func_names, class_names):
        test = stmt.test
        is_while = isinstance(stmt, ast.While)
        prefix = '循环条件' if is_while else '判断'
        verdict = self._verdict(test, vars_)
        verdict_suffix = f' → {verdict}' if verdict else ''

        # if not x
        if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
            if isinstance(test.operand, ast.Name):
                var = test.operand.id
                val = self._var_val(vars_, var)
                if val in ('True', 'False'):
                    # `if not found:` where found is a bool is a flag check,
                    # not a null check.
                    return ExecutionEvent(
                        event_type='condition', narration=f'判断：not {var} → {verdict}',
                        semantic_tags=['branch'], target_var=var,
                        depth_delta=depth_delta, visual_priority=3,
                    )
                return ExecutionEvent(
                    event_type='condition', narration=f'检查 {var} 是否为空 → {val}{verdict_suffix}',
                    semantic_tags=['null_check', 'base_case'], target_var=var,
                    depth_delta=depth_delta, visual_priority=3,
                )

        # Compare with None
        if isinstance(test, ast.Compare):
            left_name = self._find_primary_var(test.left)
            for op, comparator in zip(test.ops, test.comparators):
                if self._is_none(comparator):
                    val = self._var_val(vars_, left_name)
                    if isinstance(op, ast.Is):
                        return ExecutionEvent(
                            event_type='condition', narration=f'检查 {left_name} 是不是空 → {val}{verdict_suffix}',
                            semantic_tags=['null_check', 'base_case'], target_var=left_name,
                            depth_delta=depth_delta, visual_priority=3,
                        )
                    if isinstance(op, ast.IsNot):
                        return ExecutionEvent(
                            event_type='condition', narration=f'检查 {left_name} 有没有值 → {val}{verdict_suffix}',
                            semantic_tags=['null_check'], target_var=left_name,
                            depth_delta=depth_delta, visual_priority=3,
                        )

        # Generic condition — show the full condition and whether it held.
        cond_str = self._expr_to_str(test)
        primary_var = self._find_primary_var(test)
        return ExecutionEvent(
            event_type='condition', narration=f'{prefix}：{cond_str}{verdict_suffix}',
            semantic_tags=['branch'], target_var=primary_var, depth_delta=depth_delta,
        )


class ReturnRule(SemanticRule):
    """Handles: return expr"""

    def match(self, stmt, code, vars_, depth):
        return isinstance(stmt, ast.Return)

    def narrate(self, stmt, code, vars_, depth, depth_delta, func_names, class_names):
        if stmt.value is None:
            return ExecutionEvent(
                event_type='return', narration='返回（没有值）',
                semantic_tags=['return'], depth_delta=depth_delta, visual_priority=4,
            )

        expr_str = self._expr_to_str(stmt.value)

        if isinstance(stmt.value, ast.Call):
            call_name = self._call_name(stmt.value)
            if call_name in func_names:
                return ExecutionEvent(
                    event_type='return', narration='返回递归调用的结果',
                    semantic_tags=['return', 'recursion'], depth_delta=depth_delta, visual_priority=4,
                )

        val = self._var_val(vars_, expr_str.split('.')[0].split('[')[0])
        if val == '?':
            # Show the actual value of the returned expression when it can be
            # computed from the snapshot (dict/list/arithmetic), else the source.
            computed = self._eval(stmt.value, vars_)
            if computed is not _UNKNOWN and not isinstance(computed, (list, dict, tuple, set)):
                val = repr(computed)[:60]
            elif computed is not _UNKNOWN:
                val = repr(computed)[:80]
        return ExecutionEvent(
            event_type='return', narration=f'返回 {val if val != "?" else expr_str}',
            semantic_tags=['return'], depth_delta=depth_delta, visual_priority=4,
        )


class LoopRule(SemanticRule):
    """Handles: for x in iter:, for i, x in enumerate(iter):"""

    def match(self, stmt, code, vars_, depth):
        return isinstance(stmt, ast.For)

    def narrate(self, stmt, code, vars_, depth, depth_delta, func_names, class_names):
        target = stmt.target
        if isinstance(target, (ast.Tuple, ast.List)):
            names = []
            for t in target.elts:
                if isinstance(t, (ast.Tuple, ast.List)):
                    names.extend(self._get_name(e) for e in t.elts)
                else:
                    names.append(self._get_name(t))
        else:
            names = [self._get_name(target)]
        vals = ', '.join(self._var_val(vars_, n) for n in names)
        iter_str = self._expr_to_str(stmt.iter)
        names_str = ', '.join(names)
        shown = vals.strip(', ')
        # Settled values only exist once the iteration has started; on the
        # loop header before the first iteration, names are simply pending.
        if not shown or shown == '?' or all(v == '?' for v in [x.strip() for x in vals.split(',')]):
            narration = f'开始循环：{names_str} 依次取自 {iter_str}'
        else:
            narration = f'循环：{names_str} = {shown}（来自 {iter_str}）'
        return ExecutionEvent(
            event_type='loop', narration=narration,
            semantic_tags=['loop', 'iteration'], target_var=names[0], depth_delta=depth_delta,
        )


class PointerMoveRule(SemanticRule):
    """Handles: x = x.next, x = x.left, current = current.next"""

    def match(self, stmt, code, vars_, depth):
        if not isinstance(stmt, ast.Assign):
            return False
        if len(stmt.targets) != 1:
            return False
        value = stmt.value
        return (isinstance(value, ast.Attribute)
                and isinstance(value.value, ast.Name)
                and value.attr in ('next', 'prev', 'left', 'right', 'children', 'child', 'parent'))

    def narrate(self, stmt, code, vars_, depth, depth_delta, func_names, class_names):
        target = self._get_name(stmt.targets[0])
        obj_name = stmt.value.value.id
        attr = stmt.value.attr
        val = self._var_val(vars_, target)
        old_val = self._var_val(vars_, obj_name)
        # Node objects don't have a readable repr — say it in words instead.
        shown = '下一个节点' if val.startswith('<') else val

        return ExecutionEvent(
            event_type='pointer_move',
            narration=f'{target} 沿着 .{attr} 走到 {shown}',
            semantic_tags=['pointer', 'traversal'],
            target_var=target,
            pointer_move=PointerMove(pointer=target, from_object=old_val, to_object=val, via=attr),
            depth_delta=depth_delta, visual_priority=6,
        )


class RecursiveCallRule(SemanticRule):
    """Handles: dfs(x.left), traverse(head.next) as standalone statements — only known functions."""

    def match(self, stmt, code, vars_, depth):
        if not (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call)):
            return False
        call = stmt.value
        name = self._call_name(call)
        # Only match direct function calls, not method calls (x.method())
        if isinstance(call.func, ast.Attribute) and isinstance(call.func.value, ast.Name):
            return False  # Let ListOpRule handle method calls
        return True

    def narrate(self, stmt, code, vars_, depth, depth_delta, func_names, class_names):
        call = stmt.value
        call_name = self._call_name(call)
        args_str = ', '.join(self._expr_to_str(a) for a in call.args)

        if call_name in func_names:
            return ExecutionEvent(
                event_type='recursive_call', narration=f'递归调用 {call_name}({args_str})',
                semantic_tags=['recursion'], depth_delta=depth_delta, visual_priority=5,
            )
        return ExecutionEvent(
            event_type='function_call', narration=f'调用 {call_name}({args_str})',
            semantic_tags=['function_call'], depth_delta=depth_delta,
        )


class ListOpRule(SemanticRule):
    """Handles: x.append(y), x.extend(y)"""

    def match(self, stmt, code, vars_, depth):
        if not (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call)):
            return False
        call = stmt.value
        return (isinstance(call.func, ast.Attribute)
                and isinstance(call.func.value, ast.Name)
                and call.func.attr in ('append', 'extend', 'insert', 'remove', 'pop', 'sort', 'reverse',
                                       'add', 'discard'))

    def narrate(self, stmt, code, vars_, depth, depth_delta, func_names, class_names):
        call = stmt.value
        obj = call.func.value.id
        method = call.func.attr
        val = self._var_val(vars_, obj)
        shown = f' → {val}' if val != '?' else ''

        if method in ('add', 'discard') and call.args:
            arg = self._expr_to_str(call.args[0])
            if method == 'add':
                narration = f'把 {arg} 加进 {obj}{shown}'
            else:
                narration = f'从 {obj} 删掉 {arg}{shown}'
            return ExecutionEvent(
                event_type='list_op', narration=narration,
                semantic_tags=['list_mutation'], target_var=obj,
                depth_delta=depth_delta,
            )

        if method == 'append' and call.args:
            arg = self._expr_to_str(call.args[0])
            return ExecutionEvent(
                event_type='list_op', narration=f'把 {arg} 加进 {obj}{shown}',
                semantic_tags=['list_mutation', 'append'], target_var=obj,
                depth_delta=depth_delta,
            )
        if method == 'pop':
            return ExecutionEvent(
                event_type='list_op', narration=f'从 {obj} 弹出末尾{shown}',
                semantic_tags=['list_mutation'], target_var=obj, depth_delta=depth_delta,
            )
        if method in ('sort', 'reverse'):
            verb = '排序' if method == 'sort' else '反转'
            return ExecutionEvent(
                event_type='list_op', narration=f'把 {obj} {verb}{shown}',
                semantic_tags=['list_mutation'], target_var=obj, depth_delta=depth_delta,
            )
        return ExecutionEvent(
            event_type='list_op', narration=f'对 {obj} 调用 {method}(){shown}',
            semantic_tags=['list_mutation'], target_var=obj, depth_delta=depth_delta,
        )


class ClassDefRule(SemanticRule):
    """Handles: class X:"""

    def match(self, stmt, code, vars_, depth):
        return isinstance(stmt, ast.ClassDef)

    def narrate(self, stmt, code, vars_, depth, depth_delta, func_names, class_names):
        return ExecutionEvent(
            event_type='class_def', narration=f'定义类 {stmt.name}',
            semantic_tags=['class_definition'], depth_delta=depth_delta,
        )


class FunctionDefRule(SemanticRule):
    """Handles: def x():"""

    def match(self, stmt, code, vars_, depth):
        return isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef))

    def narrate(self, stmt, code, vars_, depth, depth_delta, func_names, class_names):
        return ExecutionEvent(
            event_type='function_def', narration=f'定义函数 {stmt.name}',
            semantic_tags=['function_definition'], depth_delta=depth_delta,
        )


class FallbackRule(SemanticRule):
    """Catch-all for unrecognized statements."""

    def match(self, stmt, code, vars_, depth):
        return True

    def narrate(self, stmt, code, vars_, depth, depth_delta, func_names, class_names):
        code = code.strip()
        if code == 'pass':
            return ExecutionEvent(event_type='pass', narration='跳过', semantic_tags=[])
        if code == 'break':
            return ExecutionEvent(event_type='break', narration='跳出循环', semantic_tags=['loop_control'])
        if code == 'continue':
            return ExecutionEvent(event_type='continue', narration='继续下一次循环', semantic_tags=['loop_control'])
        if code.startswith('#'):
            return ExecutionEvent(event_type='comment', narration=code, semantic_tags=[])
        if code.startswith('import ') or code.startswith('from '):
            return ExecutionEvent(event_type='import', narration=f'导入：{code}', semantic_tags=[])
        if code.startswith('else'):
            return ExecutionEvent(event_type='condition', narration='否则（前面的条件不成立时走这里）', semantic_tags=['branch'])
        if code.startswith('except'):
            tail = code[len('except'):].strip().rstrip(':').strip()
            return ExecutionEvent(event_type='condition', narration=f'捕获异常：{tail}' if tail else '捕获异常', semantic_tags=['branch'])
        if code.startswith('finally'):
            return ExecutionEvent(event_type='condition', narration='最后无论如何都会执行的收尾', semantic_tags=['branch'])
        if code.startswith('try'):
            return ExecutionEvent(event_type='condition', narration='开始尝试执行（出错时转入 except）', semantic_tags=['branch'])
        if code.startswith('raise '):
            return ExecutionEvent(event_type='raise', narration=f'主动报错：{code[len("raise "):]}', semantic_tags=['exception'], visual_priority=4)
        return ExecutionEvent(event_type='unknown', narration=code, semantic_tags=[])


# ─── Registry ───────────────────────────────────────────────────

class RuleRegistry:
    """Ordered rule dispatcher — first match wins."""

    def __init__(self):
        self.rules: List[SemanticRule] = [
            PointerMoveRule(),    # Must be before AssignRule (x = x.next is an Assign)
            ListOpRule(),         # Must be before RecursiveCallRule (method calls first)
            RecursiveCallRule(),  # Direct function calls only
            AugAssignRule(),
            AssignRule(),
            ConditionRule(),
            ReturnRule(),
            LoopRule(),
            ClassDefRule(),
            FunctionDefRule(),
            FallbackRule(),      # Must be last
        ]

    def dispatch(self, stmt: ast.AST, code: str, vars_: Dict[str, Any],
                 depth: int, depth_delta: int, func_names: set, class_names: set) -> ExecutionEvent:
        for rule in self.rules:
            if rule.match(stmt, code, vars_, depth):
                return rule.narrate(stmt, code, vars_, depth, depth_delta, func_names, class_names)
        return ExecutionEvent(event_type='unknown', narration=code)


# ─── Main Narrator ──────────────────────────────────────────────

class SemanticNarrator:
    """AST-based semantic analyzer — entry point."""

    def __init__(self, code: str):
        self.code = code
        self._func_names: set = set()
        self._class_names: set = set()
        self._registry = RuleRegistry()
        self._parse()

    # The expression helpers live on SemanticRule; reuse them on the narrator
    # so it can format source snippets exactly like the rules do.
    _expr_to_str = SemanticRule._expr_to_str
    _get_name = SemanticRule._get_name
    _var_val = SemanticRule._var_val
    _namespace = SemanticRule._namespace
    _eval = SemanticRule._eval
    _call_name = SemanticRule._call_name
    _comp_to_str = SemanticRule._comp_to_str
    _verdict = ConditionRule._verdict

    def _called_name(self, stmt: ast.AST) -> Optional[str]:
        """Name of the function called directly by this statement, if any."""
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
            return self._call_name(stmt.value)
        if isinstance(stmt, ast.Assign) and isinstance(stmt.value, ast.Call):
            return self._call_name(stmt.value)
        if isinstance(stmt, ast.Return) and isinstance(stmt.value, ast.Call):
            return self._call_name(stmt.value)
        return None

    def _parse(self):
        try:
            tree = ast.parse(self.code)
            for node in ast.walk(tree):
                if isinstance(node, ast.FunctionDef):
                    self._func_names.add(node.name)
                elif isinstance(node, ast.ClassDef):
                    self._class_names.add(node.name)
        except SyntaxError:
            pass

    def analyze_step(self, code_line: str, vars_snapshot: Dict[str, Any],
                     depth: int = 0, prev_depth: int = 0,
                     step_index: int = 0, call_id: int = 0,
                     return_value: Optional[str] = None,
                     attr_changes: Optional[List[dict]] = None,
                     raised_error: Optional[dict] = None,
                     line_runs: Optional[List[dict]] = None,
                     before_vars: Optional[Dict[str, Any]] = None,
                     current_func: Optional[str] = None) -> ExecutionEvent:
        """Analyze a single execution step and return unified IR."""
        code = (code_line or '').strip()
        depth_delta = depth - prev_depth

        # An exception on this line (caught or not) is the most important fact
        # about it: a `try: return a / b` that raises must not be narrated as a
        # normal return.
        if raised_error:
            err_type = raised_error.get("type") or "错误"
            err_msg = raised_error.get("message") or ""
            detail = f"{err_type}: {err_msg}" if err_msg else err_type
            event = ExecutionEvent(
                step=step_index, event_type='raise',
                narration=f'这一行出错了：{detail}',
                semantic_tags=['exception'], target_var=self._find_target_var(code),
                depth=depth, call_id=call_id, depth_delta=depth_delta,
                visual_priority=4,
            )
            return event

        stmt = self._parse_stmt(code)
        if stmt is None:
            return ExecutionEvent(
                step=step_index, event_type='unknown', narration=code,
                depth=depth, call_id=call_id, depth_delta=depth_delta,
            )

        event = self._registry.dispatch(
            stmt, code, vars_snapshot, depth, depth_delta,
            self._func_names, self._class_names,
        )
        # A call to a user-defined function is only a recursive call when it
        # is the function currently running that calls itself. `bar` calling
        # `foo` (or the script calling `foo` at top level) is plain delegation.
        if current_func and 'recursion' in event.semantic_tags:
            called = self._called_name(stmt)
            if called and called != current_func:
                if event.event_type == 'recursive_call':
                    event.event_type = 'function_call'
                if event.narration.startswith('递归调用 '):
                    event.narration = '调用 ' + event.narration[len('递归调用 '):]
                elif event.narration == '返回递归调用的结果':
                    event.narration = f'返回 {called}() 的结果'
                event.semantic_tags = [
                    t for t in event.semantic_tags if t != 'recursion'
                ]
                if 'function_call' not in event.semantic_tags:
                    event.semantic_tags.append('function_call')
        # The recorder knows what the frame actually handed back — use it
        # instead of guessing from the return expression.
        if isinstance(stmt, ast.Return) and return_value is not None:
            event.narration = f'返回 {return_value}'
        # Attribute mutations (`self.count += x`, `n1.next = n2`) do not change
        # the local variable snapshots — attach the attribute diff so the line
        # says what it did and the replay can show it.
        if attr_changes and isinstance(stmt, (ast.Assign, ast.AugAssign)):
            if isinstance(stmt, ast.AugAssign):
                target = stmt.target
            else:
                target = stmt.targets[0]
            if isinstance(target, ast.Attribute):
                target_path = _attr_path(target)
                for ch in attr_changes:
                    if ch.get("path") == target_path:
                        new_show = _attr_value_show(vars_snapshot, ch)
                        if ch.get("old") is None:
                            event.narration = f'{ch["path"]} 设成 {new_show}'
                        else:
                            event.narration = f'{ch["path"]} 从 {ch["old"]} 变成 {new_show}'
                        break
        # One-line compound statements keep their inline body on the same
        # source line as the header. The header rule alone would say "循环条件
        # → 假" (the value at exit) and hide that the body ran and what it did.
        if line_runs or isinstance(stmt, (ast.If, ast.While, ast.For)):
            inline = self._narrate_inline(code, stmt, vars_snapshot, before_vars,
                                          line_runs, return_value)
            if inline:
                event.narration = inline
        event.step = step_index
        event.depth = depth
        event.call_id = call_id
        return event

    def _narrate_inline(self, code: str, stmt: ast.AST,
                        vars_snapshot: Dict[str, Any],
                        before_vars: Optional[Dict[str, Any]],
                        line_runs: Optional[List[dict]],
                        return_value: Optional[str]) -> Optional[str]:
        """Narration for a line that is more than a bare header.

        Returns None for ordinary multi-line headers (`for x in xs:`), which
        keep the rule's own narration.
        """
        if isinstance(stmt, (ast.If, ast.While, ast.For)):
            if not getattr(stmt, "body", None):
                return None
            body = stmt.body[0]
            # A bare header (`if x > 3:` / `while i < n:` / `for x in xs:`) has
            # an Empty/Pass placeholder body from _parse_stmt.
            if isinstance(body, ast.Pass):
                return None
            inline_body_code = code.split(":", 1)[1].strip() if ":" in code else ""
            if not inline_body_code:
                return None
        else:
            inline_body_code = ""

        # A return on the same line: say what was returned, not just the test.
        if return_value is not None and isinstance(stmt, (ast.If, ast.While, ast.For)):
            if code.startswith("else"):
                return f'否则，直接返回 {return_value}'
            cond = self._verdict_or_cond(stmt, vars_snapshot)
            return f'{cond}，于是直接返回 {return_value}'

        # `while True: break` — the body runs once and exits through break
        # (a no-op change, so it has no line_runs and no net delta).
        if isinstance(stmt, ast.While) and isinstance(stmt.body[0], ast.Break):
            return '循环只走了第一遍就跳出了'

        # Loop whose body ran: show how many passes and what moved.
        if isinstance(stmt, (ast.For, ast.While)):
            target = None
            if isinstance(stmt, ast.For):
                names = self._target_names(stmt.target)
                target = names[0] if names else None
                header = f'循环 {self._get_name(stmt.target)} 依次取自 {self._expr_to_str(stmt.iter)}'
                passes = len(line_runs or [])
            else:
                header = f'循环条件 {self._expr_to_str(stmt.test)}'
                net_delta = self._net_changed(before_vars, vars_snapshot, exclude=())
                # A while loop re-checks after its body; the pass after the
                # last same-line event shows up only in the step's net diff.
                passes = len(line_runs or []) + (1 if net_delta else 0)
            if passes == 0:
                return f'{header}：一次都没执行'
            changed = self._changed_names(line_runs or [], target)
            if not changed:
                changed = [k for k in self._net_changed(before_vars, vars_snapshot, exclude=())
                           if k != target]
            parts = [f'{header}，这一行里的 {inline_body_code} 执行了 {passes} 次']
            if changed:
                name = changed[0]
                old = self._var_val(before_vars or {}, name)
                if old == '?':
                    old = self._first_run_after(line_runs or [], name)
                final = self._var_val(vars_snapshot, name)
                end = f'{name} 从 {old} 变成 {final}' if old not in (None, '?') else f'{name} = {final}'
                parts.append(end)
            return '；'.join(parts)

        # if whose inline body ran: say what the body did.
        if isinstance(stmt, ast.If):
            if code.startswith("else"):
                # `else: x = 1` — the condition is the implicit "everything
                # above was false".
                if isinstance(stmt.body[0], ast.Assign) and before_vars:
                    target = stmt.body[0].targets[0]
                    if isinstance(target, ast.Name):
                        old = self._var_val(before_vars, target.id)
                        new = self._var_val(vars_snapshot, target.id)
                        if old != '?' and new != '?' and old != new:
                            return f'否则 → {target.id} 从 {old} 变成 {new}'
                return f'否则 → 执行 {inline_body_code}'
            cond = self._verdict_or_cond(stmt, vars_snapshot)
            verdict = self._verdict(stmt.test, vars_snapshot)
            if verdict == '真':
                # Compare before vs after for a plain assignment in the body.
                if isinstance(stmt.body[0], ast.Assign) and before_vars:
                    target = stmt.body[0].targets[0]
                    if isinstance(target, ast.Name):
                        old = self._var_val(before_vars, target.id)
                        new = self._var_val(vars_snapshot, target.id)
                        if old != '?' and new != '?' and old != new:
                            return f'{cond} 成立 → {target.id} 从 {old} 变成 {new}'
                return f'{cond} 成立 → 执行 {inline_body_code}'
            if verdict == '假':
                return f'{cond} 不成立，这一行的 {inline_body_code} 没执行'
            return f'{cond} → {inline_body_code}'
        return None

    def _net_changed(self, before_vars: Optional[Dict[str, Any]],
                     vars_snapshot: Dict[str, Any], exclude: tuple = ()) -> List[str]:
        before = before_vars or {}
        out: List[str] = []
        for name, now in vars_snapshot.items():
            if name in exclude:
                continue
            old = before.get(name)
            old_val = old.get('value') if isinstance(old, dict) else old
            now_val = now.get('value') if isinstance(now, dict) else now
            if old_val != now_val:
                out.append(name)
        return out

    def _verdict_or_cond(self, stmt: ast.AST, vars_: Dict[str, Any]) -> str:
        if isinstance(stmt, (ast.If, ast.While)):
            cond = self._expr_to_str(stmt.test)
            verdict = self._verdict(stmt.test, vars_)
            return f'{cond}（{verdict}）' if verdict else cond
        return ''

    @staticmethod
    def _target_names(node: ast.AST) -> List[str]:
        if isinstance(node, ast.Name):
            return [node.id]
        if isinstance(node, (ast.Tuple, ast.List)):
            out: List[str] = []
            for e in node.elts:
                out.extend(SemanticNarrator._target_names(e))
            return out
        return []

    def _changed_names(self, line_runs: List[dict], target: Optional[str]) -> List[str]:
        changed: List[str] = []
        for run in line_runs:
            for name in run.get("changed", []):
                if name != target and name not in changed:
                    changed.append(name)
        return changed

    def _first_run_after(self, line_runs: List[dict], var: str) -> Optional[str]:
        for run in line_runs:
            if var in (run.get("after") or {}):
                return run["after"][var]
        return None

    @staticmethod
    def _find_target_var(code: str) -> Optional[str]:
        """Name of the assignment target on a line (for exception steps)."""
        try:
            node = ast.parse(code).body[0]
        except Exception:
            return None
        if isinstance(node, ast.Assign) and node.targets:
            t = node.targets[0]
            if isinstance(t, ast.Name):
                return t.id
        if isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
            return node.target.id
        return None

    def _parse_stmt(self, code: str) -> Optional[ast.AST]:
        if not code:
            return None
        try:
            return ast.parse(code).body[0]
        except SyntaxError:
            # Branch headers reach us as standalone lines: `else:` / `elif`
            # cannot parse alone, and `try:` / `except ...:` body lines should
            # not turn the whole step into an unknown.
            stripped = code.strip()
            # `elif cond: body` / `else: body` — rewrite to a parsable inline
            # `if`, keeping the inline body so the narrator can describe it.
            if stripped.startswith('elif '):
                rest = stripped[len('elif '):]
                try:
                    return ast.parse('if ' + rest + '\n    pass').body[0]
                except SyntaxError:
                    pass
                try:
                    return ast.parse('if ' + rest).body[0]
                except SyntaxError:
                    pass
            if stripped.startswith('else:') and stripped[len('else:'):].strip():
                try:
                    node = ast.parse('if True: ' + stripped[len('else:'):].strip()).body[0]
                    return node
                except SyntaxError:
                    pass
            if stripped.startswith('try'):
                return ast.Expr(value=ast.Name(id='try', ctx=ast.Load()))
            elif stripped.startswith('else'):
                return ast.Expr(value=ast.Name(id='else', ctx=ast.Load()))
            elif stripped.startswith('except'):
                return ast.Expr(value=ast.Name(id='except', ctx=ast.Load()))
            elif stripped.startswith('finally'):
                return ast.Expr(value=ast.Name(id='finally', ctx=ast.Load()))
            try:
                return ast.parse(code + '\n    pass').body[0]
            except SyntaxError:
                return None
