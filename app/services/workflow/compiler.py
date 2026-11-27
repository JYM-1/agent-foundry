from __future__ import annotations

from collections import defaultdict
from typing import Annotated, Any, TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

from app.schemas.workflow import WorkflowSpec
from app.services.workflow.nodes import NodeRuntime, make_node_function


def merge_dicts(left: dict | None, right: dict | None) -> dict:
    return {**(left or {}), **(right or {})}


class GraphState(TypedDict, total=False):
    input: dict[str, Any]
    vars: dict[str, Any]
    node_outputs: Annotated[dict[str, Any], merge_dicts]
    last_node: str
    route: str
    answer: str


def _dedupe(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        if value not in seen:
            seen.add(value)
            result.append(value)
    return result


def compile_workflow(spec: WorkflowSpec, runtime: NodeRuntime, checkpointer: InMemorySaver) -> Any:
    builder = StateGraph(GraphState)
    for node in spec.nodes:
        builder.add_node(node.id, make_node_function(node, runtime))

    builder.add_edge(START, spec.entry)

    outgoing: dict[str, list[Any]] = defaultdict(list)
    for edge in spec.edges:
        outgoing[edge.source].append(edge)

    for node in spec.nodes:
        edges = outgoing.get(node.id, [])
        if not edges:
            builder.add_edge(node.id, END)
            continue
        conditional = [edge for edge in edges if edge.when is not None]
        unconditional = [edge.target for edge in edges if edge.when is None]
        if not conditional:
            for target in _dedupe(unconditional):
                builder.add_edge(node.id, target)
            continue

        routes: dict[str, list[str]] = defaultdict(list)
        for edge in conditional:
            values = edge.when.route if isinstance(edge.when.route, list) else [edge.when.route]
            for value in values:
                routes[value].append(edge.target)

        def path(state: GraphState, routes: dict[str, list[str]] = routes, defaults: list[str] = unconditional) -> Any:
            targets = list(defaults)
            route = state.get("route")
            if route is not None:
                targets.extend(routes.get(str(route), []))
            targets = _dedupe(targets)
            return targets if targets else END

        builder.add_conditional_edges(node.id, path)

    return builder.compile(checkpointer=checkpointer)
