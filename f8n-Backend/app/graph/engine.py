from collections import defaultdict, deque
from contextlib import nullcontext

from app.agents.observability import is_langsmith_enabled, trace_span
from app.blocks.registry import get_block

ACTION_CATEGORY = "action"


def topological_order(graph: dict) -> tuple[list[str], dict[str, dict], dict[str, list]]:
    """Compute topological execution order and validate the graph is a DAG."""
    nodes = {n["id"]: n for n in graph.get("nodes", [])}
    edges = graph.get("edges", [])

    incoming = defaultdict(list)  # node_id -> [(source_id, source_handle, target_handle)]
    adjacency = defaultdict(list)
    indegree = {node_id: 0 for node_id in nodes}
    for edge in edges:
        source, target = edge.get("source"), edge.get("target")
        if source not in nodes or target not in nodes:
            continue
        incoming[target].append((source, edge.get("sourceHandle"), edge.get("targetHandle")))
        adjacency[source].append(target)
        indegree[target] += 1

    order = []
    queue = deque([node_id for node_id, deg in indegree.items() if deg == 0])
    remaining = dict(indegree)
    while queue:
        node_id = queue.popleft()
        order.append(node_id)
        for nxt in adjacency[node_id]:
            remaining[nxt] -= 1
            if remaining[nxt] == 0:
                queue.append(nxt)

    if len(order) != len(nodes):
        raise ValueError("Strategy graph has a cycle and cannot be executed")

    return order, nodes, incoming


def validate_graph(graph: dict) -> list[str]:
    """Validate block types, DAG acyclicity, and port type compatibility. Returns error messages."""
    if not isinstance(graph, dict):
        return ["Graph must be an object with 'nodes' and 'edges'"]

    errors: list[str] = []
    nodes_list = graph.get("nodes", [])
    edges_list = graph.get("edges", [])
    if not isinstance(nodes_list, list) or not isinstance(edges_list, list):
        return ["Graph 'nodes' and 'edges' must be lists"]

    node_specs = {}
    for node in nodes_list:
        node_id = node.get("id")
        node_type = node.get("type")
        if not node_id or not node_type:
            errors.append("Every node must have an 'id' and 'type'")
            continue
        try:
            node_specs[node_id] = get_block(node_type).spec
        except ValueError as exc:
            errors.append(str(exc))

    for edge in edges_list:
        src = edge.get("source")
        tgt = edge.get("target")
        src_handle = edge.get("sourceHandle")
        tgt_handle = edge.get("targetHandle")
        if src not in node_specs or tgt not in node_specs:
            continue
        src_ports = {p.name: p for p in node_specs[src].outputs}
        tgt_ports = {p.name: p for p in node_specs[tgt].inputs}
        if src_handle and src_handle not in src_ports:
            errors.append(f"Unknown output port '{src_handle}' on node '{src}'")
        if tgt_handle and tgt_handle not in tgt_ports:
            errors.append(f"Unknown input port '{tgt_handle}' on node '{tgt}'")
        if src_handle in src_ports and tgt_handle in tgt_ports:
            src_type = src_ports[src_handle].data_type
            tgt_type = tgt_ports[tgt_handle].data_type
            # Allow any value into generic `object` ports (e.g., action.log's message port).
            if src_type != tgt_type and tgt_type != "object":
                errors.append(
                    f"Incompatible edge {src}.{src_handle} ({src_type}) -> {tgt}.{tgt_handle} ({tgt_type})"
                )

    try:
        topological_order(graph)
    except ValueError as exc:
        errors.append(str(exc))

    return errors


class GraphEngine:
    """Executes one "tick" of a strategy graph (a historical bar during a backtest,
    or a live poll during paper trading) and returns any action signals it produced.

    The graph format mirrors React Flow's node/edge shape directly, so the frontend
    canvas can be serialized to `graph_json` with no transformation:
        {"nodes": [{"id", "type", "config"}, ...],
         "edges": [{"source", "sourceHandle", "target", "targetHandle"}, ...]}
    """

    def run_tick(self, graph: dict, ctx) -> list:
        order, nodes, incoming = topological_order(graph)
        has_agents = any(str(nodes[nid].get("type", "")).startswith("agent.") for nid in order)
        session_id = getattr(ctx, "session_id", None) if ctx is not None else None
        mode = "live_paper" if session_id is not None else "backtest_or_eval"

        tick_cm = (
            trace_span(
                name="f8n.graph_tick",
                run_type="chain",
                inputs={"node_count": len(order), "mode": mode},
                metadata={"session_id": session_id, "mode": mode},
                tags=[mode],
            )
            if (has_agents and is_langsmith_enabled())
            else nullcontext()
        )

        outputs = {}
        signals = []
        prev_node_id = getattr(ctx, "current_node_id", None) if ctx is not None else None
        with tick_cm as span:
            try:
                for node_id in order:
                    node = nodes[node_id]
                    block_cls = get_block(node["type"])
                    block_inputs = {}
                    for source_id, source_handle, target_handle in incoming.get(node_id, []):
                        block_inputs[target_handle] = outputs.get(source_id, {}).get(source_handle)

                    if ctx is not None and hasattr(ctx, "current_node_id"):
                        ctx.current_node_id = node_id
                    result = block_cls().execute(node.get("config") or {}, block_inputs, ctx) or {}
                    outputs[node_id] = result

                    if block_cls.spec.category == ACTION_CATEGORY and result.get("triggered"):
                        signals.append({"node_id": node_id, **result})
            finally:
                if ctx is not None and hasattr(ctx, "current_node_id"):
                    ctx.current_node_id = prev_node_id
            if span is not None:
                span.set_outputs({"signals_triggered": len(signals)})

        return signals
