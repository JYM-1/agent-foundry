from __future__ import annotations

import re
from typing import Any

import jinja2
from jinja2.sandbox import SandboxedEnvironment

from app.core.errors import ValidationError
from app.schemas.workflow import ConditionSpec
from app.services.prompts import render_template

_FULL_EXPR = re.compile(r"^\s*\{\{\s*(.+?)\s*\}\}\s*$", re.DOTALL)
_env = SandboxedEnvironment(autoescape=False)
_MISSING = object()


def build_context(state: dict[str, Any]) -> dict[str, Any]:
    outputs = state.get("node_outputs") or {}
    last_node = state.get("last_node")
    return {
        "input": state.get("input") or {},
        "vars": state.get("vars") or {},
        "nodes": outputs,
        "last": outputs.get(last_node, {}) if last_node else {},
        "route": state.get("route"),
        "answer": state.get("answer"),
        "session": state.get("session") or {},
    }


def lookup(context: dict[str, Any], path: str) -> Any:
    current: Any = {"input": context["input"], "vars": context["vars"], "nodes": context["nodes"], **context}
    for part in path.split("."):
        if part == "":
            continue
        if isinstance(current, dict):
            if part not in current:
                return _MISSING
            current = current[part]
        elif isinstance(current, list):
            try:
                current = current[int(part)]
            except (ValueError, IndexError):
                return _MISSING
        else:
            return _MISSING
    return current


def resolve_path(state: dict[str, Any], path: str) -> Any:
    value = lookup(build_context(state), path)
    return _MISSING if value is _MISSING else value


def _eval_expression(expression: str, context: dict[str, Any], *, strict: bool) -> Any:
    try:
        value = _env.compile_expression(expression, undefined_to_none=False)(**context)
    except Exception as exc:
        if strict:
            raise ValidationError(f"failed to evaluate expression '{expression}': {exc}") from exc
        return None
    if isinstance(value, jinja2.Undefined):
        if strict:
            raise ValidationError(f"undefined variable in expression '{expression}'")
        return None
    return value


def resolve_value(value: Any, context: dict[str, Any], *, strict: bool = True) -> Any:
    if isinstance(value, str):
        match = _FULL_EXPR.match(value)
        if match:
            return _eval_expression(match.group(1), context, strict=strict)
        if "{{" in value or "{%" in value:
            try:
                return render_template(value, context, strict=strict)
            except ValidationError:
                raise
        return value
    if isinstance(value, dict):
        return {key: resolve_value(item, context, strict=strict) for key, item in value.items()}
    if isinstance(value, list):
        return [resolve_value(item, context, strict=strict) for item in value]
    return value


def render_value(value: Any, context: dict[str, Any], *, strict: bool = True) -> str:
    resolved = resolve_value(value, context, strict=strict)
    if isinstance(resolved, str):
        return resolved
    import json

    return json.dumps(resolved, ensure_ascii=False)


def evaluate_condition(state: dict[str, Any], condition: ConditionSpec) -> bool:
    actual = resolve_path(state, condition.path)
    op = condition.op
    expected = condition.value

    if op == "exists":
        return actual is not _MISSING and actual is not None
    if actual is _MISSING:
        return op == "ne"
    if op == "eq":
        return actual == expected
    if op == "ne":
        return actual != expected
    if op in {"contains", "not_contains"}:
        if isinstance(actual, str):
            found = str(expected) in actual
        elif isinstance(actual, (list, tuple, set, dict)):
            found = expected in actual
        else:
            found = str(expected) in str(actual)
        return found if op == "contains" else not found
    if op in {"gt", "gte", "lt", "lte"}:
        try:
            left, right = float(actual), float(expected)
        except (TypeError, ValueError):
            return False
        return {"gt": left > right, "gte": left >= right, "lt": left < right, "lte": left <= right}[op]
    if op == "in":
        if isinstance(expected, (list, tuple, set, dict)):
            return actual in expected
        return str(actual) in str(expected)
    if op == "regex":
        try:
            return re.search(str(expected), str(actual)) is not None
        except re.error:
            return False
    return False


def collect_route_hint(node_type: str) -> str:
    return {
        "router": "router node sets state.route",
        "approval": "approval node sets approved/rejected routes",
    }.get(node_type, "")
