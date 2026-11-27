from __future__ import annotations

from collections import defaultdict
from typing import Any

from pydantic import ValidationError as PydanticValidationError

from app.core.constants import NodeType
from app.core.errors import ValidationError
from app.schemas.common import ValidationReport, ValidationWarning
from app.schemas.workflow import (
    ApprovalNodeConfig,
    EndNodeConfig,
    LLMNodeConfig,
    NodeSpec,
    RAGNodeConfig,
    RouterNodeConfig,
    TemplateNodeConfig,
    ToolNodeConfig,
    WorkflowDiffResponse,
    WorkflowSpec,
    NodeChange,
)

_CONFIG_MODELS: dict[NodeType, Any] = {
    NodeType.LLM: LLMNodeConfig,
    NodeType.RAG: RAGNodeConfig,
    NodeType.TOOL: ToolNodeConfig,
    NodeType.ROUTER: RouterNodeConfig,
    NodeType.TEMPLATE: TemplateNodeConfig,
    NodeType.APPROVAL: ApprovalNodeConfig,
    NodeType.END: EndNodeConfig,
}


def parse_node_config(node: NodeSpec) -> Any:
    model = _CONFIG_MODELS.get(node.type)
    if model is None:
        if node.config:
            raise ValidationError(f"node '{node.id}' of type {node.type} does not accept config")
        return None
    try:
        return model.model_validate(node.config)
    except PydanticValidationError as exc:
        raise ValidationError(f"node '{node.id}' has invalid config", details=exc.errors()) from exc


def _unconditional_cycle(nodes: list[str], edges: list[tuple[str, str]]) -> list[str] | None:
    adjacency: dict[str, list[str]] = defaultdict(list)
    for source, target in edges:
        adjacency[source].append(target)
    state: dict[str, int] = {}
    stack: list[str] = []

    def visit(node: str) -> list[str] | None:
        state[node] = 1
        stack.append(node)
        for neighbour in adjacency.get(node, []):
            if state.get(neighbour, 0) == 1:
                return stack[stack.index(neighbour) :] + [neighbour]
            if state.get(neighbour, 0) == 0:
                found = visit(neighbour)
                if found:
                    return found
        stack.pop()
        state[node] = 2
        return None

    for node in nodes:
        if state.get(node, 0) == 0:
            found = visit(node)
            if found:
                return found
    return None


def validate_spec(spec: WorkflowSpec) -> ValidationReport:
    errors: list[str] = []
    warnings: list[ValidationWarning] = []
    node_map = {node.id: node for node in spec.nodes}
    if len(node_map) != len(spec.nodes):
        errors.append("node ids must be unique")

    for node in spec.nodes:
        try:
            config = parse_node_config(node)
        except ValidationError as exc:
            errors.append(f"{exc.message}: {exc.details}")
            config = None
        if node.type == NodeType.LLM and config is not None:
            has_prompt = bool(config.prompt) or config.prompt_ref is not None
            if not has_prompt:
                errors.append(f"node '{node.id}': llm node needs prompt or prompt_ref")
            if config.prompt and config.prompt_ref:
                warnings.append(
                    ValidationWarning(
                        code="prompt_conflict",
                        message=f"node '{node.id}': prompt_ref overrides inline prompt",
                        node_id=node.id,
                    )
                )

    starts = [node for node in spec.nodes if node.type == NodeType.START]
    ends = [node for node in spec.nodes if node.type == NodeType.END]
    if len(starts) != 1:
        errors.append("workflow must contain exactly one start node")
    if not ends:
        warnings.append(ValidationWarning(code="no_end_node", message="workflow has no explicit end node"))
    if starts and spec.entry != starts[0].id:
        errors.append("entry must reference the start node")
    if spec.entry and spec.entry not in node_map:
        errors.append(f"entry node '{spec.entry}' does not exist")

    for edge in spec.edges:
        if edge.source not in node_map:
            errors.append(f"edge source '{edge.source}' does not exist")
        if edge.target not in node_map:
            errors.append(f"edge target '{edge.target}' does not exist")
        if edge.source == edge.target and edge.when is None:
            errors.append(f"self loop without condition on '{edge.source}'")
        if edge.source in node_map and node_map[edge.source].type == NodeType.END:
            errors.append(f"end node '{edge.source}' cannot have outgoing edges")

    unconditionals = [(e.source, e.target) for e in spec.edges if e.when is None]
    cycle = _unconditional_cycle(list(node_map), unconditionals)
    if cycle:
        errors.append(f"unconditional cycle detected: {' -> '.join(cycle)}")

    outgoing: dict[str, list[Any]] = defaultdict(list)
    for edge in spec.edges:
        outgoing[edge.source].append(edge)
    for node in spec.nodes:
        if node.type != NodeType.END and not outgoing.get(node.id):
            warnings.append(
                ValidationWarning(
                    code="dead_end",
                    message=f"node '{node.id}' has no outgoing edge; the run ends there",
                    node_id=node.id,
                )
            )

    reachable = set()
    if spec.entry in node_map:
        stack = [spec.entry]
        while stack:
            current = stack.pop()
            if current in reachable:
                continue
            reachable.add(current)
            stack.extend(edge.target for edge in outgoing.get(current, []))
        for node in spec.nodes:
            if node.id not in reachable:
                warnings.append(
                    ValidationWarning(
                        code="unreachable_node",
                        message=f"node '{node.id}' is not reachable from entry",
                        node_id=node.id,
                    )
                )

    produced_routes: dict[str, set[str]] = defaultdict(set)
    conditional_routes: dict[str, set[str]] = defaultdict(set)
    for edge in spec.edges:
        if edge.when is not None:
            routes = edge.when.route if isinstance(edge.when.route, list) else [edge.when.route]
            conditional_routes[edge.source].update(routes)
    for node in spec.nodes:
        if node.type == NodeType.ROUTER:
            try:
                config = RouterNodeConfig.model_validate(node.config)
            except PydanticValidationError:
                continue
            produced_routes[node.id].update(rule.route for rule in config.rules)
            produced_routes[node.id].update(config.options)
            produced_routes[node.id].add(config.default_route)
        elif node.type == NodeType.APPROVAL:
            try:
                config = ApprovalNodeConfig.model_validate(node.config)
            except PydanticValidationError:
                continue
            produced_routes[node.id].update({config.approve_route, config.reject_route})
    for source, routes in conditional_routes.items():
        node = node_map.get(source)
        if node is None:
            continue
        if node.type not in {NodeType.ROUTER, NodeType.APPROVAL}:
            warnings.append(
                ValidationWarning(
                    code="unexpected_route_source",
                    message=f"node '{source}' has conditional edges but type {node.type} does not set a route",
                    node_id=source,
                )
            )
        produced = produced_routes.get(source, set())
        if produced:
            unknown = sorted(routes - produced)
            if unknown:
                warnings.append(
                    ValidationWarning(
                        code="unmatched_route",
                        message=f"node '{source}' edges reference routes never produced: {unknown}",
                        node_id=source,
                    )
                )
            unused = sorted(produced - routes)
            if unused and len(unused) > 1:
                warnings.append(
                    ValidationWarning(
                        code="unused_route",
                        message=f"node '{source}' can produce routes with no outgoing edge: {unused}",
                        node_id=source,
                    )
                )

    return ValidationReport(valid=not errors, errors=errors, warnings=warnings)


def diff_specs(from_spec: WorkflowSpec, to_spec: WorkflowSpec) -> WorkflowDiffResponse:
    from_nodes = {node.id: node for node in from_spec.nodes}
    to_nodes = {node.id: node for node in to_spec.nodes}
    changes: list[NodeChange] = []
    for node_id in sorted(set(from_nodes) | set(to_nodes)):
        if node_id not in from_nodes:
            changes.append(NodeChange(node_id=node_id, kind="added"))
        elif node_id not in to_nodes:
            changes.append(NodeChange(node_id=node_id, kind="removed"))
        else:
            before, after = from_nodes[node_id], to_nodes[node_id]
            fields = [
                field
                for field in ("type", "config", "retry", "timeout_s", "name")
                if getattr(before, field) != getattr(after, field)
            ]
            if fields:
                changes.append(NodeChange(node_id=node_id, kind="changed", fields=fields))

    def edge_keys(spec: WorkflowSpec) -> set[str]:
        keys = set()
        for edge in spec.edges:
            route = ""
            if edge.when is not None:
                route = edge.when.route if isinstance(edge.when.route, str) else ",".join(edge.when.route)
            keys.add(f"{edge.source}->{edge.target}" + (f"[{route}]" if route else ""))
        return keys

    return WorkflowDiffResponse(
        from_version=0,
        to_version=0,
        nodes=changes,
        edges_added=sorted(edge_keys(to_spec) - edge_keys(from_spec)),
        edges_removed=sorted(edge_keys(from_spec) - edge_keys(to_spec)),
        variables_changed=from_spec.variables != to_spec.variables,
        entry_changed=from_spec.entry != to_spec.entry,
    )
