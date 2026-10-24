"""Root cause query engine — traverse causal graph to find error origins."""

from __future__ import annotations

import heapq
import math
import os
import sys
import tempfile
from typing import Dict, List, Optional, Set, Tuple

from core.graph import CausalGraph
from core.node import CodeNode
from core.edge_types import EdgeType

# Step cost when walking backwards along an edge. Lower cost = stronger
# causal signal: an exception hop is direct evidence of "why the error
# happened"; control flow is weak context.
_EDGE_COST: Dict[EdgeType, float] = {
    EdgeType.THROWS: 0.0,
    EdgeType.CONFIG_INFLUENCE: 0.5,
    EdgeType.DATA_DEPENDENCY: 1.0,
    EdgeType.RUNTIME_TRACE: 1.5,
    EdgeType.CALL_RELATION: 2.0,
    EdgeType.CONTROL_FLOW: 3.0,
}
_DEFAULT_EDGE_COST = 3.0

# Penalties for entering nodes that are context rather than causes. They stay
# walkable so the chain can cross function boundaries, but the algorithm
# strongly prefers paths that avoid them.
_BORING_LINE_PENALTY = 6.0
_EXTERNAL_FILE_PENALTY = 8.0

_BORING_KEYWORDS = {"def", "class", "import", "from", "async", "@"}


class RootCauseQuery:
    """Query the causal graph for root causes and code existence reasons.

    Root cause selection follows a single minimum-cost path backwards from the
    error node (Dijkstra over incoming edges), so the reported root cause is
    the strongest causal origin on the best path — not the node a full-graph
    DFS happened to visit last.
    """

    def __init__(self, graph: CausalGraph, project_root: Optional[str] = None):
        self.graph = graph
        self.project_root = (
            os.path.normcase(os.path.abspath(project_root)) if project_root else None
        )

    # ── Chain selection ──────────────────────────────────────────────

    def get_root_cause_chain(
        self,
        node_id: str,
        max_depth: int = 20,
    ) -> List[dict]:
        """Trace backwards from an error node along its best causal path.

        Returns the chain ordered from the error node outwards. Each link has:
        - node_id, file_path, line_number, code_content, semantic_label
        - incoming_edges: the edge used on the path (parent → this node)
        - depth: distance from the error node

        The last link is the root cause candidate.
        """
        start = self.graph.get_node(node_id)
        if not start:
            return []

        project_root = self.project_root
        if project_root is None and start.file_path:
            project_root = os.path.normcase(
                os.path.dirname(os.path.abspath(start.file_path))
            )

        path = self._best_back_path(node_id, max_depth, project_root)
        return self._clean_chain(path, project_root)

    def _clean_chain(
        self,
        path: List[Tuple[str, Optional[str], Optional[EdgeType]]],
        project_root: Optional[str],
    ) -> List[dict]:
        """Turn the raw best path into a presentable chain.

        Pass-through nodes (empty lines, def/import lines, external files) are
        context, not causes — they are dropped so the chain reads as a causal
        story. The error node and the final root cause node are always kept,
        as are config nodes.
        """
        if not path:
            return []

        def keep(i: int, node: Optional[CodeNode]) -> bool:
            if node is None:
                return False
            if i == 0 or i == len(path) - 1:
                return True
            if node.node_type == "CONFIG":
                return True
            if self._is_boring_line(node):
                return False
            if self._is_external_file(node.file_path, project_root):
                return False
            return True

        kept: List[Tuple[int, CodeNode]] = []
        for i, (nid, _, _) in enumerate(path):
            node = self.graph.get_node(nid)
            if keep(i, node):
                kept.append((i, node))
        if not kept:
            return []

        chain: List[dict] = []
        for depth, (i, node) in enumerate(kept):
            _, parent_id, etype = path[i]
            # When intermediate pass-through nodes were dropped, attribute the
            # link to the nearest kept node towards the error; the edge type
            # stays the final hop into this node.
            if i > 0:
                prev_kept = max(j for j, _ in kept if j < i)
                parent_id = path[prev_kept][0]
            chain.append({
                "node_id": node.node_id,
                "file_path": node.file_path,
                "line_number": node.line_number,
                "code_content": node.code_content,
                "node_type": node.node_type,
                "semantic_label": node.semantic_label,
                "depth": depth,
                "incoming_edges": (
                    [{"from": parent_id, "type": etype.value}]
                    if (etype is not None and i > 0)
                    else []
                ),
            })
        return chain

    def _best_back_path(
        self,
        start_id: str,
        max_depth: int,
        project_root: Optional[str],
    ) -> List[Tuple[str, Optional[str], Optional[EdgeType]]]:
        """Minimum-cost backward path from start_id to the best chain end."""
        dist: Dict[str, float] = {start_id: 0.0}
        depth: Dict[str, int] = {start_id: 0}
        parent: Dict[str, Tuple[str, EdgeType]] = {}
        heap: List[Tuple[float, str]] = [(0.0, start_id)]
        visited: Set[str] = set()

        while heap:
            d, cur = heapq.heappop(heap)
            if cur in visited:
                continue
            visited.add(cur)
            if depth[cur] >= max_depth:
                continue
            for src_id, etype in self.graph.get_incoming(cur):
                if src_id in visited:
                    continue
                src = self.graph.get_node(src_id)
                if src is None:
                    continue
                step = d + _EDGE_COST.get(etype, _DEFAULT_EDGE_COST)
                step += self._node_penalty(src, project_root)
                if step < dist.get(src_id, math.inf):
                    dist[src_id] = step
                    depth[src_id] = depth[cur] + 1
                    parent[src_id] = (cur, etype)
                    heapq.heappush(heap, (step, src_id))

        end = self._pick_chain_end(start_id, visited, dist, depth, max_depth, project_root)

        path_rev: List[Tuple[str, Optional[str], Optional[EdgeType]]] = []
        cur: Optional[str] = end
        while cur is not None:
            if cur in parent:
                p, etype = parent[cur]
                path_rev.append((cur, p, etype))
                cur = p
            else:
                path_rev.append((cur, None, None))
                cur = None
        path_rev.reverse()
        return path_rev

    def _pick_chain_end(
        self,
        start_id: str,
        visited: Set[str],
        dist: Dict[str, float],
        depth: Dict[str, int],
        max_depth: int,
        project_root: Optional[str],
    ) -> str:
        """Choose the chain end: the cheapest reachable terminal node.

        A node is terminal when the chain cannot (or should not) continue:
        a config item, a node with no incoming edges, a node whose incoming
        parents are all external files, or the depth cap.
        """
        end = start_id
        best_key: Optional[Tuple[float, int]] = None
        for nid in visited:
            if nid == start_id:
                continue
            node = self.graph.get_node(nid)
            if node is None:
                continue
            incoming = self.graph.get_incoming(nid)
            terminal = (
                node.node_type == "CONFIG"
                or not incoming
                or depth[nid] >= max_depth
                or all(
                    self.graph.get_node(p) is None
                    or self._is_external_file(self.graph.get_node(p).file_path, project_root)
                    for p, _ in incoming
                )
            )
            if not terminal:
                continue
            key = (dist[nid], depth[nid])
            if best_key is None or key < best_key:
                best_key = key
                end = nid

        if end == start_id and len(visited) > 1:
            # No terminal found (dense cyclic graph) — fall back to the
            # cheapest reachable node other than the error itself.
            fallback = min(
                (nid for nid in visited if nid != start_id),
                key=lambda nid: (dist[nid], depth[nid]),
                default=start_id,
            )
            end = fallback
        return end

    # ── Cost model ───────────────────────────────────────────────────

    def _node_penalty(self, node: CodeNode, project_root: Optional[str]) -> float:
        penalty = 0.0
        if self._is_external_file(node.file_path, project_root):
            penalty += _EXTERNAL_FILE_PENALTY
        if self._is_boring_line(node):
            penalty += _BORING_LINE_PENALTY
        return penalty

    def _is_external_file(self, path: str, project_root: Optional[str]) -> bool:
        if not path:
            return True
        norm = os.path.normcase(os.path.abspath(path))
        if project_root:
            try:
                return os.path.commonpath([norm, project_root]) != project_root
            except ValueError:
                return True
        # No project root given: only treat the interpreter and temp dirs
        # (stdlib, site-packages, temp analysis files) as external.
        for base in (sys.prefix, sys.base_prefix, tempfile.gettempdir()):
            base_norm = os.path.normcase(os.path.abspath(base))
            try:
                if os.path.commonpath([norm, base_norm]) == base_norm:
                    return True
            except ValueError:
                continue
        return False

    def _is_boring_line(self, node: CodeNode) -> bool:
        code = (node.code_content or "").strip()
        if not code:
            return True
        first_token = code.split()[0] if code.split() else ""
        return first_token in _BORING_KEYWORDS or first_token.startswith("@")

    # ── Other queries ────────────────────────────────────────────────

    def get_code_existence_reason(self, node_id: str) -> dict:
        """Get the reason why a code line exists.

        Returns structured info about:
        - The code line and its purpose
        - What depends on it
        - What it depends on
        - Removal consequence
        """
        node = self.graph.get_node(node_id)
        if not node:
            return {"error": f"Node {node_id} not found"}

        # Incoming dependencies (what this line depends on)
        depends_on = []
        for src_id, etype in self.graph.get_incoming(node_id):
            src = self.graph.get_node(src_id)
            if src:
                depends_on.append({
                    "node_id": src_id,
                    "edge_type": etype.value,
                    "code_content": src.code_content,
                    "semantic_label": src.semantic_label,
                })

        # Outgoing dependents (what depends on this line)
        depended_by = []
        for dst_id, etype in self.graph.get_outgoing(node_id):
            dst = self.graph.get_node(dst_id)
            if dst:
                depended_by.append({
                    "node_id": dst_id,
                    "edge_type": etype.value,
                    "code_content": dst.code_content,
                    "semantic_label": dst.semantic_label,
                })

        # Use stored LLM analysis if available
        llm_analysis = node.root_cause_info or {}

        return {
            "node_id": node_id,
            "file_path": node.file_path,
            "line_number": node.line_number,
            "code_content": node.code_content,
            "semantic_label": node.semantic_label,
            "existence_reason": node.existence_reason,
            "depends_on": depends_on,
            "depended_by": depended_by,
            "llm_analysis": llm_analysis,
        }

    def find_error_nodes(self) -> List[CodeNode]:
        """Find all nodes marked as ERROR type."""
        return [n for n in self.graph.nodes.values() if n.node_type == "ERROR"]

    def find_config_influenced_nodes(self, config_key: str) -> List[CodeNode]:
        """Find all code nodes influenced by a specific config key."""
        config_nid = CodeNode.config_id(config_key)
        influenced = []
        for dst_id, etype in self.graph.get_outgoing(config_nid):
            if etype == EdgeType.CONFIG_INFLUENCE:
                node = self.graph.get_node(dst_id)
                if node:
                    influenced.append(node)
        return influenced

    def get_full_chain_display(self, node_id: str, max_depth: int = 20) -> str:
        """Get a human-readable display of the causal chain."""
        chain = self.get_root_cause_chain(node_id, max_depth)
        if not chain:
            return f"No causal chain found for {node_id}"

        root_dir = self.project_root
        if root_dir is None and chain[0]["file_path"]:
            root_dir = os.path.dirname(os.path.abspath(chain[0]["file_path"]))

        lines = ["=== Causal Chain (error → root cause) ===\n"]
        last = len(chain) - 1
        for i, link in enumerate(chain):
            indent = "  " * i
            edge_info = ""
            if link["incoming_edges"]:
                edge_types = [e["type"] for e in link["incoming_edges"]]
                edge_info = f" [{', '.join(edge_types)}]"

            if link["node_type"] == "CONFIG":
                where = link["node_id"]
            else:
                where = f"{self._display_path(link['file_path'], root_dir)}:{link['line_number']}"

            if link["node_type"] == "ERROR":
                marker = "🔴"
            elif i == last:
                marker = "🎯"
            else:
                marker = "  "
            lines.append(f"{indent}{marker} {where}: {link['code_content']}{edge_info}")

        lines.append(f"\nRoot cause: {chain[-1]['node_id']}")
        lines.append(f"  {chain[-1]['code_content']}")
        return "\n".join(lines)

    def _display_path(self, file_path: str, root_dir: Optional[str]) -> str:
        if not file_path:
            return "?"
        if root_dir:
            try:
                rel = os.path.relpath(file_path, root_dir)
                if not rel.startswith(".."):
                    return rel
            except ValueError:
                pass
        return file_path
